# MRH Studio Data Cleaner
Browser-based CSV and Excel data cleaning, using Python and pandas.

## Production web application
The browser selects a local file, previews up to 50 rows, removes rows with missing values, normalizes selected text columns, removes duplicates and exports CSV or XLSX. The export repeats the last successfully applied cleaning configuration against the original file. It escapes formula-like string values for spreadsheet safety; the input file remains unmodified.

Limits: 5 MiB maximum request, 10,000 rows, 64 columns, 250,000 cells, and the first worksheet only. CSV must use UTF-8 and consistent column counts. XLSX expansion is limited to 12 MiB. No server-side file storage is required. Files are processed in request memory, and the original remains in the user's browser. Temporary process/worker storage is isolated in an in-memory tmpfs. No external database or analytics are used by the web application. Optional NVIDIA AI sends anonymous aggregate statistics only after explicit consent.

## Deployment
The workflow runs only on the MRH Studio repository's main branch, using the existing self-hosted runner. It does not run pull requests. It builds a single image, runs tests inside a constrained container, checks the target port and application ownership label, and rolls back the previous Data Cleaner container if the new release fails its health/HTTP checks. No other containers or data paths are modified.

* Container: `mrh-data-cleaner`
* Local origin: `http://127.0.0.1:1709` (port collision checked before deployment)
* Internal port: 8080
* Runtime: 256 MiB RAM, 384 MiB combined memory/swap limit, 0.75 CPU
* No persistent host volume or MongoDB required. AI uses optional repository configuration.
* Existing tunnel: add a public hostname such as `data-cleaner.themrhstudio.dpdns.org` pointing to `http://127.0.0.1:1709`. The workflow does not change DNS or tunnel configuration.
* If the shared runner is not already available to this repository, the organization owner must grant it access. Do not run arbitrary pull-request code on a production runner.

## NVIDIA AI assistant

Set **repository Actions secrets** `NVIDIA_API_KEY` and `NVIDIA_AI_ACCESS_CODE` (at least 20 unpredictable characters). Set repository Actions variable `NVIDIA_MODEL` to the exact NVIDIA model ID authorized for your account (or use a secret of the same name). Select the model in the NVIDIA catalog: https://build.nvidia.com/. The application uses the fixed NVIDIA hosted OpenAI-compatible endpoint. No API key is returned to the browser. The user supplies the owner-issued access code; there is a process-local limit of three accepted AI requests per minute. Provider quotas and billing remain subject to the owner's NVIDIA account.

The AI assistant receives only anonymous column positions and aggregate statistics (counts of missing, unique, numeric-like and whitespace values), without sending column headers, raw rows or sample values to NVIDIA. It produces a validated allowlisted cleaning plan; the user must review, load options and run cleaning separately. Manual operations work without AI credentials. No live provider calls are performed by CI.

Advanced cleaning includes blank-row removal, trim/lowercase/uppercase, numeric and ISO-date conversion, filling missing values with constants/median/mode, dropping selected columns, unique normalized headers, duplicate removal, and per-column quality metrics. Invalid numeric/ISO date values turn into missing cells; preview before export. The optional AI access code is not an application login.

## Local development
```sh
python -m pip install -r requirements-web.txt
python -m unittest discover -s tests -v
gunicorn --bind 127.0.0.1:8080 --workers 1 web_server:app
```

## Original desktop and legacy server
The original `main.py`, `index.html`, `server.py` and `requirements.txt` remain intact for reference/desktop compatibility. They are not used by the production image. The legacy MongoDB/GridFS API does not provide per-user authorization and must not be exposed publicly. The production browser service uses the new `web_server.py`, `web/` and `requirements-web.txt` instead.
