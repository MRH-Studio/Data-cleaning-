"""Stateless browser API for Data Cleaner; desktop entrypoint remains separate."""
import csv
import io
import fcntl
import time
import urllib.request
import json
import os
import zipfile
from pathlib import Path

import pandas as pd
from flask import Flask, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge

ROOT = Path(__file__).resolve().parent
MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS, MAX_COLS, MAX_CELLS = 10000, 64, 250000
MAX_XLSX_EXPANDED = 12 * 1024 * 1024
app = Flask(__name__, static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = MAX_BYTES


def error(message, status=400):
    return jsonify(error=message), status


@app.after_request
def secure_headers(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


@app.errorhandler(413)
def too_large(_):
    return error("Maximum upload size is 5 MiB.", 413)


def read_table(raw, ext):
    if not raw:
        raise ValueError("Choose a non-empty file.")
    if len(raw) > MAX_BYTES:
        raise ValueError("Maximum upload size is 5 MiB.")
    if ext == "csv":
        decoded = raw.decode("utf-8-sig")
        seen = 0
        width = None
        for row in csv.reader(io.StringIO(decoded, newline=""), strict=True):
            if not row:
                continue
            if width is None:
                width = len(row)
                if width > MAX_COLS:
                    raise ValueError("Too many columns (maximum 64).")
            if len(row) != width:
                raise ValueError("CSV rows must have the same number of columns.")
            seen += 1
            if seen > MAX_ROWS + 1 or (seen - 1) * width > MAX_CELLS:
                raise ValueError("Dataset exceeds the row or cell limit.")
        df = pd.read_csv(io.StringIO(decoded), dtype=str, keep_default_na=False,
                         na_values=[""], skip_blank_lines=True, nrows=MAX_ROWS + 1)
    elif ext in ("xlsx", "xls"):
        if ext == "xlsx":
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                entries = archive.infolist()
                if len(entries) > 300 or sum(x.file_size for x in entries) > MAX_XLSX_EXPANDED:
                    raise ValueError("Excel workbook expands beyond the safe size limit.")
                if any(x.flag_bits & 1 for x in entries):
                    raise ValueError("Encrypted Excel workbooks are not supported.")
        df = pd.read_excel(io.BytesIO(raw), engine="openpyxl" if ext == "xlsx" else "xlrd",
                           sheet_name=0, nrows=MAX_ROWS + 1, dtype=object,
                           keep_default_na=False, na_values=[""])
    else:
        raise ValueError("Supported input formats: CSV, XLSX and XLS.")
    if len(df) > MAX_ROWS or len(df.columns) > MAX_COLS or df.size > MAX_CELLS:
        raise ValueError("Dataset exceeds 10,000 rows, 64 columns or 250,000 cells.")
    df.columns = [str(x) for x in df.columns]
    if any(len(c) > 100 for c in df.columns):
        raise ValueError("Column names must be 100 characters or shorter.")
    return df


BOOL_KEYS = {"remove_nulls", "drop_duplicates", "remove_blank_rows", "standardize_headers"}
COL_KEYS = {"normalize_text", "trim_text", "upper_text", "numeric_columns", "date_columns", "drop_columns", "fill_columns"}
STR_KEYS = {"fill_strategy", "fill_value"}


def validate_config(cfg):
    if not isinstance(cfg, dict) or set(cfg) - BOOL_KEYS - COL_KEYS - STR_KEYS:
        raise ValueError("Invalid cleaning options.")
    for key in BOOL_KEYS:
        if key in cfg and type(cfg[key]) is not bool:
            raise ValueError("Invalid cleaning options.")
    for key in COL_KEYS:
        cols = cfg.get(key, [])
        if not isinstance(cols, list) or len(cols) > MAX_COLS or any(not isinstance(c, str) or len(c) > 1000 for c in cols):
            raise ValueError("Invalid column selection.")
    if cfg.get("fill_strategy", "none") not in {"none", "constant", "median", "mode"}:
        raise ValueError("Invalid fill strategy.")
    if not isinstance(cfg.get("fill_value", ""), str) or len(cfg.get("fill_value", "")) > 200:
        raise ValueError("Invalid fill value.")
    return cfg


def options():
    try:
        return validate_config(json.loads(request.args.get("config", "{}")))
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid cleaning options.") from exc


def clean_table(df, cfg):
    df = df.copy()
    for key in COL_KEYS:
        if any(col not in df.columns for col in cfg.get(key, [])):
            raise ValueError("A selected column no longer exists.")
    if cfg.get("remove_blank_rows"):
        blank = df.map(lambda v: pd.isna(v) or (isinstance(v, str) and not v.strip()))
        df = df.loc[~blank.all(axis=1)]
    for col in cfg.get("trim_text", []):
        df[col] = df[col].map(lambda v: v.strip() if isinstance(v, str) else v)
    for col in cfg.get("normalize_text", []):
        df[col] = df[col].map(lambda v: v.strip().lower() if isinstance(v, str) else v)
    for col in cfg.get("upper_text", []):
        df[col] = df[col].map(lambda v: v.strip().upper() if isinstance(v, str) else v)
    for col in cfg.get("numeric_columns", []):
        df[col] = pd.to_numeric(df[col], errors="coerce").replace([float("inf"), -float("inf")], float("nan"))
    for col in cfg.get("date_columns", []):
        # Use ISO dates only; do not guess ambiguous regional date formats.
        df[col] = pd.to_datetime(df[col], format="ISO8601", errors="coerce").dt.strftime("%Y-%m-%d")
    strategy = cfg.get("fill_strategy", "none")
    for col in cfg.get("fill_columns", []):
        v = df[col]
        if strategy == "constant":
            df[col] = v.astype(object).fillna(cfg.get("fill_value", ""))
        elif strategy == "median":
            nums = pd.to_numeric(v, errors="coerce").replace([float("inf"), -float("inf")], float("nan"))
            if not nums.dropna().empty:
                df[col] = v.astype(object).fillna(float(nums.median()))
        elif strategy == "mode":
            modes = v.mode(dropna=True)
            if not modes.empty:
                df[col] = v.fillna(modes.iloc[0])
    if cfg.get("drop_columns"):
        df = df.drop(columns=cfg["drop_columns"])
        if not len(df.columns):
            raise ValueError("Keep at least one column.")
    if cfg.get("remove_nulls"):
        df = df.map(lambda v: None if isinstance(v, str) and not v.strip() else v).dropna()
    if cfg.get("drop_duplicates"):
        df = df.drop_duplicates()
    if cfg.get("standardize_headers"):
        import re
        names, used = [], set()
        for col in df.columns:
            base = re.sub(r"[^a-z0-9]+", "_", str(col).lower()).strip("_") or "column"
            name, count = base, 2
            while name in used:
                name = f"{base}_{count}"
                count += 1
            used.add(name)
            names.append(name)
        df.columns = names
    return df


def profile(df):
    columns = []
    for i, col in enumerate(df.columns):
        v = df[col]
        present = v.dropna()
        text = present.map(lambda x: isinstance(x, str))
        strings = present[text]
        numeric = pd.to_numeric(present, errors="coerce").notna().sum()
        columns.append({"index": i, "name": str(col), "missing": int(v.isna().sum()),
                        "unique": int(v.nunique(dropna=True)), "text": int(text.sum()),
                        "numeric_like": int(numeric),
                        "whitespace": int(strings.map(lambda x: x != x.strip()).sum())})
    return columns


def summary(df, original_rows):
    preview = json.loads(df.head(50).to_json(orient="values", date_format="iso", default_handler=str))
    return {"columns": list(df.columns), "preview": preview, "rows": len(df),
            "original_rows": original_rows, "missing": int(df.isna().sum().sum()),
            "duplicates": int(df.duplicated().sum()), "profile": profile(df)}


AI_URL = "https://integrate.api.nvidia.com/v1/chat/completions"
AI_USAGE_FILE = "/tmp/mrh-data-cleaner-ai-usage.json"
AI_MINUTE_LIMIT = 3
AI_DAY_LIMIT = 30


def reserve_ai_request():
    # Shared across Gunicorn worker restarts within this container. Only timestamps
    # are stored; no user identifiers or datasets are saved. Container recreation resets limits.
    now = time.time()
    with open(AI_USAGE_FILE, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            calls = [float(x) for x in json.load(f) if now - 86400 < float(x) <= now]
        except (ValueError, TypeError):
            calls = []
        if len(calls) >= AI_DAY_LIMIT or sum(t > now - 60 for t in calls) >= AI_MINUTE_LIMIT:
            return False
        calls.append(now)
        f.seek(0)
        f.truncate()
        json.dump(calls, f)
        f.flush()
        return True


def ai_enabled():
    return bool(os.getenv("NVIDIA_API_KEY") and os.getenv("NVIDIA_MODEL") and os.getenv("NVIDIA_PUBLIC_AI_ENABLED", "").lower() == "true")


@app.get("/api/features")
def features():
    return jsonify(ai_enabled=ai_enabled())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def nvidia_request(data):
    # Provider is fixed to NVIDIA; neither a file nor a client can choose the URL or model.
    body = {"model": os.environ["NVIDIA_MODEL"], "temperature": 0.2, "max_tokens": 1200,
            "messages": [
                {"role": "system", "content": "You are a data quality assistant. You receive only anonymized aggregate statistics, never rows or column names. Provide a conservative plan as JSON only, with keys reason (string), remove_nulls, drop_duplicates, remove_blank_rows, standardize_headers (booleans), trim_text, normalize_text, upper_text, numeric_columns, date_columns, drop_columns (arrays of zero-based column indexes). Do not guess date formats, do not recommend destructive deletion unless justified, do not invent values or execute code."},
                {"role": "user", "content": json.dumps(data)}]}
    if body["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b":
        body["chat_template_kwargs"] = {"enable_thinking": False}
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(AI_URL, data=json.dumps(body).encode(), method="POST",
          headers={"Authorization": "Bearer " + os.environ["NVIDIA_API_KEY"], "Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=20) as r:
        response = json.loads(r.read(65537))
    raw = response["choices"][0]["message"]["content"].strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return json.loads(raw)


@app.post("/api/ai")
def ai_suggest():
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return error("Cross-site requests are not allowed.", 403)
    if not ai_enabled():
        return error("Public AI is not enabled. Manual cleaning is available.", 503)
    if request.headers.get("X-AI-Consent") != "yes":
        return error("Consent is required before contacting NVIDIA.", 400)
    if request.mimetype != "application/octet-stream" or not request.content_length:
        return error("Choose a dataset.", 400)
    if request.content_length > MAX_BYTES:
        return error("Maximum upload size is 5 MiB.", 413)
    try:
        df = read_table(request.get_data(cache=False), request.args.get("format", "").lower())
        stats = {"rows":len(df), "duplicates":int(df.duplicated().sum()),
                 "columns":[{k:v for k,v in c.items() if k!="name"} for c in profile(df)]}
        if not reserve_ai_request():
            return error("Shared AI usage limit reached. Please try again later.", 429)
        plan = nvidia_request(stats)
        if not isinstance(plan, dict):
            raise ValueError("Invalid AI response")
        cfg = {}
        for k in BOOL_KEYS:
            if type(plan.get(k)) is bool:
                cfg[k] = plan[k]
        for k in COL_KEYS - {"fill_columns"}:
            ids = plan.get(k, [])
            if not isinstance(ids, list) or any(type(i) is not int or i<0 or i>=len(df.columns) for i in ids):
                raise ValueError("Invalid AI response")
            cfg[k] = list(dict.fromkeys(df.columns[i] for i in ids))
        if len(cfg.get("drop_columns", [])) >= len(df.columns):
            raise ValueError("Invalid AI response")
        return jsonify(config=validate_config(cfg), reason=str(plan.get("reason","Review the suggested operations before applying."))[:800])
    except (ValueError, KeyError, TypeError, IndexError):
        return error("AI could not produce a valid cleaning plan.", 502)
    except RequestEntityTooLarge:
        return error("Maximum upload size is 5 MiB.", 413)
    except Exception:
        return error("NVIDIA AI is unavailable or the model request failed.", 502)


def safe_cell(v):
    # Spreadsheet formula injection prevention; original input is never modified.
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def export(df, ext):
    df = df.copy()
    df.columns = [safe_cell(v) for v in df.columns]
    df = df.map(safe_cell)
    out = io.BytesIO()
    if ext == "csv":
        out.write(df.to_csv(index=False).encode("utf-8-sig"))
        mime = "text/csv"
    elif ext == "xlsx":
        df.to_excel(out, index=False, engine="openpyxl")
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        raise ValueError("Export format must be CSV or XLSX.")
    out.seek(0)
    return send_file(out, mimetype=mime, as_attachment=True, download_name=f"cleaned-data.{ext}",
                     max_age=0)


@app.get("/")
def index():
    return send_from_directory(ROOT / "web", "index.html")


@app.get("/assets/<path:name>")
def asset(name):
    if name not in {"app.js", "style.css"}:
        return error("Not found.", 404)
    return send_from_directory(ROOT / "web", name)


@app.get("/health")
def health():
    return jsonify(status="healthy")


@app.post("/api/preview")
@app.post("/api/export")
def process():
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return error("Cross-site requests are not allowed.", 403)
    if request.mimetype != "application/octet-stream":
        return error("Invalid upload content type.", 415)
    try:
        if not request.content_length:
            return error("Choose a non-empty file.")
        if request.content_length > MAX_BYTES:
            return error("Maximum upload size is 5 MiB.", 413)
        df = read_table(request.get_data(cache=False), request.args.get("format", "").lower())
        original_rows = len(df)
        df = clean_table(df, options())
        if request.path.endswith("/export"):
            return export(df, request.args.get("output", "csv"))
        return jsonify(summary(df, original_rows))
    except RequestEntityTooLarge:
        return error("Maximum upload size is 5 MiB.", 413)
    except (ValueError, UnicodeError, zipfile.BadZipFile, csv.Error, pd.errors.ParserError) as exc:
        return error(str(exc)[:240] if isinstance(exc, ValueError) and not isinstance(exc, (UnicodeError, pd.errors.ParserError)) else "Invalid data format.")
    except Exception:
        # Do not leak paths, environment data or workbook content to clients.
        return error("Unable to process the dataset. Check the file format and size.")
