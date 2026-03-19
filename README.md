# Gateway RF Validator

Gateway RF Validator is a small Tkinter desktop tool for checking LoRaWAN gateway behavior from either live LNS API data or exported event files.

It is designed for quick validation work such as confirming channel usage, spotting RF quality issues, checking join-request behavior, and comparing a gateway under test against a reference gateway.

## Features

- Analyze live LNS events by gateway EUI.
- Analyze exported `.csv`, `.xlsx`, or `.xls` event files.
- Detect the closest matching channel plan from `channel_plans.json`.
- Flag missing or unexpected uplink channels.
- Highlight out-of-range RSSI and SNR values.
- Summarize join-request behavior for EU868 and US915-style plans.
- Compare a gateway under test against a reference gateway in API mode.
- Choose an API time window of `6h`, `12h`, `24h`, `48h`, or `72h`.

## Project Files

- `rf_validator.py`: main GUI application.
- `channel_plans.json`: channel plan definitions used during analysis.
- `.env.example`: template for local API credentials.
- `requirements.txt`: Python dependencies.

## Requirements

- Python 3.10 or newer.
- A Python build with Tkinter support.
- A valid `SESSION_COOKIE` only if you want to use API mode.
- One or more API event endpoints configured through `API_URLS` for API mode.

## Setup

Create and activate a virtual environment:

```bash
python3 -m venv venv
source venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

If you want to use API mode, create a local `.env` file from the example template:

```bash
cp .env.example .env
```

Then configure these values in `.env`:

- `SESSION_COOKIE`: your `JSESSIONID_mgmt` value.
- `API_URLS`: one or more comma-separated event endpoints.

Example:

```env
SESSION_COOKIE=your-session-cookie
API_URLS=https://your-lns-host.example/rest/current/bstn/getevents
```

## Running the App

Start the GUI with:

```bash
python rf_validator.py
```

## Usage

### API mode

1. Leave `Source` set to `API`.
2. Choose the time window.
3. Enter the gateway EUI.
4. Click `Analyze`.
5. To compare two gateways, also enter the reference gateway EUI and click `Compare vs Reference`.

### File mode

1. Change `Source` to `File`.
2. Browse to a local `.csv`, `.xlsx`, or `.xls` export.
3. Click `Analyze`.

File mode does not require a `.env` file or API credentials.

API mode requires both `SESSION_COOKIE` and `API_URLS` in your local `.env`.

## Git Hygiene

The repository is configured to keep local-only and sensitive material out of Git, including:

- `.env` and other local env files containing credentials or private endpoints
- `venv/` and `.venv/`
- spreadsheet and CSV event exports
- `.DS_Store` and editor metadata

This keeps credentials and log exports local while leaving the source code and configuration safe to push to GitHub.