"""GUI tool for validating LoRaWAN gateway RF behavior from API logs or exported files."""

import json
import os
from pathlib import Path
import warnings

import pandas as pd
import requests
import tkinter as tk
from dotenv import load_dotenv
from tkinter import filedialog, messagebox, ttk


warnings.filterwarnings("ignore", message="Could not infer format")


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
SESSION_COOKIE = os.getenv("SESSION_COOKIE")
API_URLS = [url.strip() for url in os.getenv("API_URLS", "").split(",") if url.strip()]

PLAN_FILE = BASE_DIR / "channel_plans.json"
RSSI_RANGE = (-120, -30)
SNR_MIN_BY_DR = {0: -20.0, 1: -17.5, 2: -15.0, 3: -12.5, 4: -10.0, 5: -7.5, 6: -5.0}
SNR_MAX_QA = 12.0
RX2_DEFAULT_FREQ = 869.525
TIME_WINDOW_OPTIONS = ("6h", "12h", "24h", "48h", "72h")

root = None
source_var = None
duration_var = None
file_path_var = None
eui_entry = None
ref_entry = None
result_text = None
src_combo = None
dur_combo = None
file_entry = None
browse_btn = None
btn_compare = None


def fetch_lns_events(eui, url, duration_hours=24, start_offset_hours=0, limit=10000):
    if not SESSION_COOKIE:
        raise RuntimeError("SESSION_COOKIE missing in .env, set it to the JSESSIONID_mgmt value")

    params = {
        "eui": eui,
        "startTimeOffset": int(start_offset_hours * 3600),
        "newEvents": "true",
        "limit": int(limit),
        "duration": int(duration_hours * 3600),
        "sortColumn": "time",
        "sortOrder": "DESC",
    }
    cookies = {"JSESSIONID_mgmt": SESSION_COOKIE}
    response = requests.get(url, params=params, cookies=cookies, timeout=30)
    response.raise_for_status()
    return pd.DataFrame(response.json().get("data", []))


def fetch_events_for_eui(eui, duration_hours=24):
    if not API_URLS:
        raise RuntimeError("API_URLS missing in .env, set it to one or more comma-separated event endpoints")

    frames = []
    for url in API_URLS:
        try:
            data = fetch_lns_events(eui, url, duration_hours=duration_hours)
            if not data.empty:
                frames.append(data)
        except Exception as error:
            messagebox.showerror("Fetch error", f"Failed to fetch {eui} from {url}\n{error}")
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def load_channel_plans(json_path):
    json_path = Path(json_path)
    if not json_path.exists():
        messagebox.showerror("Missing file", f"Channel plan JSON not found: {json_path}")
        return {}

    with open(json_path, "r", encoding="utf-8") as file_handle:
        raw = json.load(file_handle)

    plans = {}
    for plan in raw:
        name = plan.get("name", "Unnamed")
        uplink_freqs = [round(channel.get("frequency", 0.0), 1) for channel in plan.get("uplink", [])]
        uplink_channels = [channel.get("channel") for channel in plan.get("uplink", [])]
        rx2 = float(plan.get("rx2", RX2_DEFAULT_FREQ))
        plans[name] = {
            "channels": uplink_freqs,
            "channel_numbers": set(uplink_channels),
            "rx2": rx2,
        }
    return plans


def identify_channel_plan(used_freqs, channel_plans):
    used_set = set(round(freq, 1) for freq in used_freqs if pd.notna(freq))
    for plan_name, plan in channel_plans.items():
        plan_set = set(plan["channels"])
        if used_set == plan_set:
            return plan_name, plan
        if used_set.issubset(plan_set) and used_set:
            return f"{plan_name} (partial match)", plan
    return "Unknown", {"channels": [], "channel_numbers": set(), "rx2": RX2_DEFAULT_FREQ}


def normalize_df(df):
    if df is None or df.empty:
        return pd.DataFrame()

    df = df.copy()
    df.columns = df.columns.str.strip().str.lower()

    if "frequency" in df.columns and "freq" not in df.columns:
        df["freq"] = df["frequency"]
    if "channel" in df.columns and "chnl" not in df.columns:
        df["chnl"] = df["channel"]

    if "freq" in df.columns:
        df["freq"] = df["freq"].astype(str).str.extract(r"([\d.]+)")[0].astype(float)
    for column in ["snr", "rssi", "chnl", "dr"]:
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce")

    if "type" in df.columns:
        df["type"] = (
            df["type"]
            .astype(str)
            .str.lower()
            .replace({
                "join-req": "joinrequest",
                "join request": "joinrequest",
                "join-accept": "joinaccept",
            })
        )

    if "deveui" in df.columns:
        df["deveui"] = df["deveui"].astype(str)

    return df


def get_type_series(df):
    if "type" not in df.columns:
        return pd.Series("", index=df.index, dtype="object")
    return df["type"].astype(str)


def parse_time_series(df):
    candidates = ["time", "timestamp", "ts", "event_time", "eventtime", "recv_time", "received_at", "created_at"]
    columns = [column for column in candidates if column in df.columns] or [column for column in df.columns if "time" in column]
    for column in columns:
        series = df[column]
        numeric = pd.to_numeric(series, errors="coerce")
        if numeric.notna().sum() >= len(series) * 0.5:
            median = numeric.dropna().median()
            if median > 1e11:
                timestamps = pd.to_datetime(numeric, unit="ms", errors="coerce")
            elif median > 1e9:
                timestamps = pd.to_datetime(numeric, unit="s", errors="coerce")
            else:
                timestamps = pd.to_datetime(numeric, errors="coerce")
        else:
            timestamps = pd.to_datetime(series, errors="coerce")
        if timestamps.notna().any():
            return timestamps
    return pd.Series(pd.NaT, index=df.index)


def snr_oor_row(row):
    snr = row.get("snr")
    if pd.isna(snr):
        return True

    dr_value = row.get("dr") if "dr" in row else 0
    try:
        dr_value = int(dr_value)
    except Exception:
        dr_value = 0

    lower_bound = SNR_MIN_BY_DR.get(dr_value, -20.0)
    return snr < lower_bound or snr > SNR_MAX_QA


def infer_rx_window(row, rx2_freq):
    for key in ["rxwindow", "rx_window", "rxw"]:
        if key in row and str(row[key]).strip():
            value = str(row[key]).lower()
            if value in {"rx1", "1"}:
                return "RX1"
            if value in {"rx2", "2"}:
                return "RX2"

    try:
        freq = float(row.get("freq", 0))
    except Exception:
        freq = 0.0

    return "RX2" if abs(freq - rx2_freq) < 0.001 else "RX1"


def is_us915_plan(plan_name):
    normalized_name = (plan_name or "").upper()
    return "US915" in normalized_name or "AU915" in normalized_name


def join_expected_eu868():
    return {868.1, 868.3, 868.5}


def infer_join_rows(df):
    if df is None or df.empty:
        return df.iloc[0:0]

    data_frame = df.copy()
    columns = data_frame.columns

    def normalize_text(series):
        return (
            series.astype(str)
            .str.strip()
            .str.lower()
            .str.replace(r"[\s\-_]", "", regex=True)
        )

    exact_join_tokens = {"joinrequest", "joinreq", "joinrequplink", "lorawanjoinrequest"}
    join_mask = pd.Series(False, index=data_frame.index)
    join_accept_mask = pd.Series(False, index=data_frame.index)
    rejoin_mask = pd.Series(False, index=data_frame.index)

    for column in ["type", "event", "eventtype", "msgtype", "mtype", "name", "subtype"]:
        if column in columns:
            values = normalize_text(data_frame[column])
            join_mask |= values.isin(exact_join_tokens)
            join_accept_mask |= values.isin({"joinaccept", "joinacc", "lorawanjoinaccept"})
            rejoin_mask |= values.str.contains(r"\brejoin", regex=True)

    uplink_mask = pd.Series(True, index=data_frame.index)
    for column in ["direction", "dir"]:
        if column in columns:
            direction_values = normalize_text(data_frame[column])
            uplink_mask &= direction_values.isin({"uplink", "up", "rx", "rxup"})

    mask = join_mask & ~join_accept_mask & ~rejoin_mask & uplink_mask
    join_rows = data_frame[mask].copy()
    if join_rows.empty:
        return join_rows

    freq_column = None
    for candidate in ["freq", "frequency", "freq_hz", "uplink_freq", "f_hz"]:
        if candidate in columns:
            freq_column = candidate
            break

    if freq_column:
        series = data_frame.loc[join_rows.index, freq_column].astype(str)
        numeric = pd.to_numeric(series, errors="coerce")
        if numeric.notna().any() and numeric.max() > 1e6:
            join_rows["freq"] = numeric / 1e6
        else:
            join_rows["freq"] = pd.to_numeric(series.str.extract(r"([\d.]+)")[0], errors="coerce")
    else:
        text_columns = [column for column in ["description", "details"] if column in columns]
        if text_columns:
            combined = data_frame.loc[join_rows.index, text_columns].astype(str).agg(" ".join, axis=1)
            join_rows["freq"] = pd.to_numeric(combined.str.extract(r"(\d{3}\.\d{1,3})")[0], errors="coerce")
        else:
            join_rows["freq"] = pd.NA

    if "chnl" in columns:
        join_rows["chnl"] = pd.to_numeric(data_frame.loc[join_rows.index, "chnl"], errors="coerce")
    elif "channel" in columns:
        join_rows["chnl"] = pd.to_numeric(data_frame.loc[join_rows.index, "channel"], errors="coerce")

    return join_rows


def analyze_dataframe(df, eui_hint=""):
    df = normalize_df(df)
    if df.empty:
        return "No valid data in file or API result."

    time_series = parse_time_series(df)
    start_time_str = "N/A"
    end_time_str = "N/A"
    if time_series.notna().any():
        start_time_str = pd.to_datetime(time_series.min()).strftime("%Y-%m-%d %H:%M:%S")
        end_time_str = pd.to_datetime(time_series.max()).strftime("%Y-%m-%d %H:%M:%S")

    type_series = get_type_series(df)
    uplinks = df[type_series.str.contains("uplink", na=False)].copy()
    downlinks = df[type_series.str.contains("downlink|joinaccept", na=False)].copy()

    channel_plans = load_channel_plans(PLAN_FILE)
    used_freqs = uplinks["freq"].dropna().unique() if "freq" in uplinks.columns else []
    plan_name, plan = identify_channel_plan(used_freqs, channel_plans)
    valid_channels = set(plan["channel_numbers"])
    rx2_freq = float(plan.get("rx2", RX2_DEFAULT_FREQ))
    valid_freq_range = (min(plan["channels"], default=0.0), max(plan["channels"], default=0.0))

    used_channels = set(uplinks["chnl"].dropna().astype(int)) if "chnl" in uplinks.columns else set()
    if "EU868" in plan_name:
        used_channels.discard(16)
        valid_channels = {channel for channel in valid_channels if channel != 16}
    missing_channels = sorted(valid_channels - used_channels)

    invalid_rssi = uplinks[~uplinks["rssi"].between(*RSSI_RANGE)] if "rssi" in uplinks.columns else pd.DataFrame()
    if "snr" in uplinks.columns:
        uplinks["snr_oor"] = uplinks.apply(snr_oor_row, axis=1)
        invalid_snr = uplinks[uplinks["snr_oor"]]
    else:
        uplinks["snr_oor"] = False
        invalid_snr = pd.DataFrame()

    if not downlinks.empty:
        downlinks["rxw"] = downlinks.apply(lambda row: infer_rx_window(row, rx2_freq), axis=1)
    rx1_dl = int((downlinks.get("rxw", pd.Series(dtype="object")) == "RX1").sum())
    rx2_dl = int((downlinks.get("rxw", pd.Series(dtype="object")) == "RX2").sum())

    joins = infer_join_rows(df)
    join_lines = [f"Join Requests seen: {len(joins)}"]
    if not joins.empty:
        join_freqs = sorted(set(round(freq, 3) for freq in joins["freq"].dropna())) if "freq" in joins.columns else []
        if not is_us915_plan(plan_name):
            expected = join_expected_eu868()
            used = set(round(freq, 1) for freq in join_freqs)
            missing = sorted(expected - used)
            join_lines.append("Used freqs: " + (", ".join(f"{freq:.3f} MHz" for freq in join_freqs) if join_freqs else "None"))
            join_lines.append("Missing: " + (", ".join(f"{freq:.1f} MHz" for freq in missing) if missing else "None"))
        else:
            join_channels = sorted(set(int(channel) for channel in joins.get("chnl", pd.Series(dtype=float)).dropna().astype(int))) if "chnl" in joins.columns else []
            if join_channels:
                join_lines.append(f"Unique join channels used: {len(join_channels)} of 64")
            if join_freqs:
                join_lines.append("Join freqs used: " + ", ".join(f"{freq:.3f} MHz" for freq in join_freqs))
    else:
        join_lines.append("No join requests found")

    device_issue_lines = []
    if "deveui" in uplinks.columns:
        for device, group in uplinks.groupby("deveui"):
            issues = []
            snr_bad = group[group["snr_oor"]]
            if not snr_bad.empty:
                issues.append(f"{len(snr_bad)} packets with SNR out of range")
            if "rssi" in group.columns:
                rssi_bad = group[~group["rssi"].between(*RSSI_RANGE)]
                if not rssi_bad.empty:
                    issues.append(f"{len(rssi_bad)} packets with RSSI out of range")
            if "freq" in group.columns:
                freq_issues = group[~group["freq"].between(*valid_freq_range)]
                if not freq_issues.empty:
                    bad_freqs = ", ".join(f"{freq:.1f} MHz" for freq in sorted(set(freq_issues["freq"].dropna())))
                    issues.append(f"frequency issues on {bad_freqs}")
            if "chnl" in group.columns and valid_channels:
                channel_issues = group[~group["chnl"].isin(valid_channels)]
                if not channel_issues.empty:
                    bad_channels = ", ".join(str(int(channel)) for channel in sorted(set(channel_issues["chnl"].dropna())))
                    issues.append(f"unexpected channels used {bad_channels}")
                if "EU868" in plan_name and 16 in group["chnl"].dropna().astype(int).unique():
                    issues.append("warning: channel 16 detected (non-standard for EU868)")
            if issues:
                device_issue_lines.append(f"Device {device}: " + "; ".join(issues))

    lines = [
        "========== SUMMARY ==========",
        f"Gateway EUI / File: {eui_hint or 'N/A'}",
        f"Log Start Time: {start_time_str}",
        f"Log End Time: {end_time_str}",
        f"Matched Channel Plan: {plan_name}",
        f"Allowed Frequencies: {', '.join(f'{freq:.1f} MHz' for freq in plan['channels']) if plan['channels'] else 'N/A'}",
        f"RX2 Frequency: {rx2_freq} MHz",
        "",
        "========== UPLINK ANALYSIS ==========",
        f"Used Uplink Channels: {', '.join(str(channel) for channel in sorted(used_channels)) if used_channels else 'N/A'}",
        f"Missing Uplink Channels: {', '.join(str(channel) for channel in missing_channels) if missing_channels else 'None'}",
        f"Uplink count: {len(uplinks)}",
        "",
        "========== DOWNLINK ANALYSIS ==========",
        f"Inferred RX1 downlinks: {rx1_dl}",
        f"Inferred RX2 downlinks: {rx2_dl}",
        "",
        "========== QUALITY METRICS ==========",
        f"Invalid RSSI values: {len(invalid_rssi)}",
        f"Invalid SNR values: {len(invalid_snr)}",
        "",
        "========== JOIN REQUEST ANALYSIS ==========",
        *join_lines,
        "",
        "========== DEVICE ISSUES ==========",
    ]

    if device_issue_lines:
        lines.extend(device_issue_lines)
    else:
        lines.append("None")

    return "\n".join(lines)


def analyze_gateway_api(eui, duration_hours):
    df_all = fetch_events_for_eui(eui, duration_hours=duration_hours)
    if df_all.empty:
        return f"No logs found for gateway {eui}."
    return analyze_dataframe(df_all, eui_hint=eui)


def analyze_gateway_file(path):
    file_path = Path(path)
    if file_path.suffix.lower() in {".xlsx", ".xls"}:
        workbook = pd.ExcelFile(file_path)
        df = workbook.parse(workbook.sheet_names[0])
    else:
        df = pd.read_csv(file_path)
    return analyze_dataframe(df, eui_hint=file_path.name)


def compare_gateways(eui_ref, eui_new, duration_hours):
    if not eui_ref or not eui_new:
        return "Provide both Reference EUI and Gateway Under Test EUI."

    reference_df = normalize_df(fetch_events_for_eui(eui_ref, duration_hours=duration_hours))
    candidate_df = normalize_df(fetch_events_for_eui(eui_new, duration_hours=duration_hours))
    if reference_df.empty:
        return f"No logs for reference gateway {eui_ref}."
    if candidate_df.empty:
        return f"No logs for gateway under test {eui_new}."

    reference_types = get_type_series(reference_df)
    candidate_types = get_type_series(candidate_df)
    reference_uplinks = reference_df[reference_types.str.contains("uplink", na=False)].copy()
    candidate_uplinks = candidate_df[candidate_types.str.contains("uplink", na=False)].copy()

    reference_rssi = reference_uplinks.groupby("dr")["rssi"].mean()
    candidate_rssi = candidate_uplinks.groupby("dr")["rssi"].mean()
    reference_snr = reference_uplinks.groupby("dr")["snr"].mean()
    candidate_snr = candidate_uplinks.groupby("dr")["snr"].mean()
    data_rates = sorted(
        set(reference_rssi.dropna().index)
        .union(set(candidate_rssi.dropna().index))
        .union(set(reference_snr.dropna().index))
        .union(set(candidate_snr.dropna().index))
    )

    reference_uplinks["snr_oor"] = reference_uplinks.apply(snr_oor_row, axis=1)
    candidate_uplinks["snr_oor"] = candidate_uplinks.apply(snr_oor_row, axis=1)

    lines = [
        "========== COMPARISON ==========",
        f"Reference EUI: {eui_ref}",
        f"Gateway Under Test: {eui_new}",
        f"Time window: last {duration_hours} h",
        "",
        "Per DR mean RSSI; tolerance 3 dB:",
    ]

    overall_verdict = "PASS"
    for dr in data_rates:
        ref_rssi = reference_rssi.get(dr, float("nan"))
        new_rssi = candidate_rssi.get(dr, float("nan"))
        if pd.isna(ref_rssi) or pd.isna(new_rssi):
            lines.append(f"DR{int(dr)}: missing RSSI data")
            continue
        delta = new_rssi - ref_rssi
        verdict = "PASS" if abs(delta) <= 3 else "FAIL"
        if verdict == "FAIL":
            overall_verdict = "FAIL"
        lines.append(f"DR{int(dr)}: ref {ref_rssi:.1f} dBm; new {new_rssi:.1f} dBm; delta {delta:.1f} dB -> {verdict}")

    lines += ["", "Per DR mean SNR; tolerance 3 dB:"]
    for dr in data_rates:
        ref_snr = reference_snr.get(dr, float("nan"))
        new_snr = candidate_snr.get(dr, float("nan"))
        if pd.isna(ref_snr) or pd.isna(new_snr):
            lines.append(f"DR{int(dr)}: missing SNR data")
            continue
        delta = new_snr - ref_snr
        verdict = "PASS" if abs(delta) <= 3 else "FAIL"
        if verdict == "FAIL":
            overall_verdict = "FAIL"
        lines.append(f"DR{int(dr)}: ref {ref_snr:.1f} dB; new {new_snr:.1f} dB; delta {delta:.1f} dB -> {verdict}")

    lines += ["", "SNR out of range rate per DR:"]
    for label, frame in [("Reference", reference_uplinks), ("New", candidate_uplinks)]:
        parts = []
        for dr, group in frame.groupby("dr"):
            parts.append(f"DR{int(dr)}: {100.0 * group['snr_oor'].mean():.1f}%")
        lines.append(f"{label}: " + (", ".join(parts) if parts else "N/A"))

    lines += ["", f"Overall verdict: {overall_verdict}"]
    return "\n".join(lines)


def browse_file():
    path = filedialog.askopenfilename(
        title="Select events file",
        filetypes=[("Excel", "*.xlsx *.xls"), ("CSV", "*.csv"), ("All files", "*.*")],
    )
    if path:
        file_path_var.set(path)


def run_analyze():
    try:
        if source_var.get() == "File":
            path = file_path_var.get().strip()
            if not path:
                messagebox.showwarning("Missing file", "Please choose a file")
                return
            result = analyze_gateway_file(path)
        else:
            eui = eui_entry.get().strip()
            if not eui:
                messagebox.showwarning("Missing EUI", "Please enter Gateway EUI")
                return
            hours = int(duration_var.get().replace("h", ""))
            result = analyze_gateway_api(eui, duration_hours=hours)
    except Exception as error:
        result = f"Error: {error}"

    result_text.delete(1.0, tk.END)
    result_text.insert(tk.END, result)


def run_compare():
    if source_var.get() != "API":
        messagebox.showinfo("API only", "Gateway comparison is only available in API mode.")
        return

    eui_new = eui_entry.get().strip()
    eui_ref = ref_entry.get().strip()
    if not eui_new or not eui_ref:
        messagebox.showwarning("Missing EUI", "Enter both Reference and Under Test EUIs")
        return

    try:
        hours = int(duration_var.get().replace("h", ""))
        result = compare_gateways(eui_ref, eui_new, duration_hours=hours)
    except Exception as error:
        result = f"Error: {error}"

    result_text.delete(1.0, tk.END)
    result_text.insert(tk.END, result)


def sync_source_state(*_args):
    is_api_mode = source_var.get() == "API"

    file_state = "disabled" if is_api_mode else "normal"
    api_state = "normal" if is_api_mode else "disabled"
    duration_state = "readonly" if is_api_mode else "disabled"
    compare_state = "normal" if is_api_mode else "disabled"

    file_entry.configure(state=file_state)
    browse_btn.configure(state=file_state)
    eui_entry.configure(state=api_state)
    ref_entry.configure(state=api_state)
    dur_combo.configure(state=duration_state)
    btn_compare.configure(state=compare_state)


def main():
    global root, source_var, duration_var, file_path_var
    global eui_entry, ref_entry, result_text
    global src_combo, dur_combo, file_entry, browse_btn, btn_compare

    root = tk.Tk()
    root.title("Gateway RF Validator")

    frame = ttk.Frame(root, padding=10)
    frame.pack(fill="both", expand=True)

    source_var = tk.StringVar(value="API")
    ttk.Label(frame, text="Source").grid(row=0, column=0, sticky="w")
    src_combo = ttk.Combobox(frame, textvariable=source_var, values=["API", "File"], state="readonly", width=10)
    src_combo.grid(row=0, column=1, sticky="w", padx=6)

    ttk.Label(frame, text="Time window").grid(row=0, column=2, sticky="e")
    duration_var = tk.StringVar(value="24h")
    dur_combo = ttk.Combobox(frame, textvariable=duration_var, values=list(TIME_WINDOW_OPTIONS), state="readonly", width=6)
    dur_combo.grid(row=0, column=3, sticky="w", padx=6)

    file_path_var = tk.StringVar(value="")
    ttk.Label(frame, text="Events file").grid(row=1, column=0, sticky="w")
    file_entry = ttk.Entry(frame, textvariable=file_path_var, width=46)
    file_entry.grid(row=1, column=1, columnspan=2, sticky="we", padx=6)
    browse_btn = ttk.Button(frame, text="Browse", command=browse_file)
    browse_btn.grid(row=1, column=3, sticky="w")

    ttk.Label(frame, text="Gateway Under Test EUI").grid(row=2, column=0, sticky="w")
    eui_entry = ttk.Entry(frame, width=46)
    eui_entry.grid(row=2, column=1, columnspan=3, sticky="we", padx=6, pady=4)

    ttk.Label(frame, text="Reference Gateway EUI").grid(row=3, column=0, sticky="w")
    ref_entry = ttk.Entry(frame, width=46)
    ref_entry.grid(row=3, column=1, columnspan=3, sticky="we", padx=6, pady=4)

    btn_analyze = ttk.Button(frame, text="Analyze", command=run_analyze)
    btn_analyze.grid(row=4, column=0, pady=8, sticky="we")

    btn_compare = ttk.Button(frame, text="Compare vs Reference", command=run_compare)
    btn_compare.grid(row=4, column=1, pady=8, sticky="we")

    result_text = tk.Text(frame, wrap="word", height=30, width=100, font=("Courier New", 11))
    result_text.grid(row=5, column=0, columnspan=4, sticky="nsew", pady=6)

    for column in range(4):
        frame.columnconfigure(column, weight=1)
    frame.rowconfigure(5, weight=1)

    source_var.trace_add("write", sync_source_state)
    sync_source_state()
    root.mainloop()


if __name__ == "__main__":
    main()
