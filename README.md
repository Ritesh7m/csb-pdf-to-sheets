# CSB PDF → Google Sheets

A local web app for the accounts team. Paste a Google Drive folder link or ID, then click **Import and append**. PDFs are read sequentially and each new shipment is appended to the existing accounts sheet. The folder field starts empty on each page load.

Default folder: https://drive.google.com/drive/folders/1NzUp0NuoG6mWq_TtKvNAI6mRtlykawmr

Destination: https://docs.google.com/spreadsheets/d/1au0ezdaEWUNvjTauVbEMbWoVppnV5KtbhvPN4Zy5pRo/edit#gid=0

## Run on Windows

Python 3.11 or newer is required. From this project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Enter the folder and click **Import and append**. The page shows a compact progress summary and any import errors. Use one server process/worker so concurrent import requests share the same lock. Keep the server running while an import runs. Refreshing the browser resumes progress tracking; restarting the server clears job history.

Alternatively, run `start.ps1` after installing the dependencies.

## Connect Google once

All application credentials and Google settings live in the project-root `.env`. A blank `.env` is already provided; `.env.example` is the safe template for another checkout. Real values belong only in `.env`, which Git ignores. The application no longer loads a separate service-account JSON file. Keep `.env` local and do not paste its contents into chat.

1. **Select/create a project.** Open [Google Cloud Console](https://console.cloud.google.com/projectselector2/home/dashboard). Create a project named `CSB Accounts Importer`, or select an existing project you control.
2. **Enable both APIs in that same project.** Open [Google Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com) and click **Enable**. Repeat for [Google Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com).
3. **Create a service account.** Open [IAM & Admin → Service Accounts](https://console.cloud.google.com/iam-admin/serviceaccounts), click **Create service account**, and name it `csb-accounts-importer`. You can leave the optional project role and user-access steps empty. Directly shared Drive/Sheets files do not require a Cloud project Editor/Owner role or domain-wide delegation.
4. **Download a key.** Open the new service account → **Keys** → **Add key** → **Create new key** → **JSON** → **Create**. Open the downloaded JSON locally. If your organization blocks key creation, ask its administrator for an approved authentication method; do not change organization policies to bypass it.
5. **Fill `.env`.** Copy the five JSON fields using the table below. Preserve the full private key and its literal `\n` sequences, enclosed in single quotes. The sheet and sample-folder IDs are already filled in. The downloaded JSON is only the source for these values; the app reads `.env` directly.
6. **Grant file permissions.** Copy the service account's `client_email` (ending in `iam.gserviceaccount.com`). Open the [sample Drive folder](https://drive.google.com/drive/folders/1NzUp0NuoG6mWq_TtKvNAI6mRtlykawmr) → **Share** → add that email as **Viewer**. Open the [destination spreadsheet](https://docs.google.com/spreadsheets/d/1au0ezdaEWUNvjTauVbEMbWoVppnV5KtbhvPN4Zy5pRo/edit#gid=0) → **Share** → add the same email as **Editor**. Uncheck **Notify people**. Keep general access unchanged. If Workspace blocks the share, ask the file owner/administrator for help.
7. **Restart and test.** Stop any running app with `Ctrl+C`, then run `start.ps1`. Open http://127.0.0.1:8000, enter the folder, and click **Import and append**. The import validates the key, enabled APIs, file access, and sheet headers. Review the summary and use **Open sheet** to verify appended rows. Shipments with the same AWB and CSB number already present are counted as **already in sheet** and are not added again.

| Field in downloaded JSON | Variable in `.env` |
| --- | --- |
| `project_id` | `GOOGLE_PROJECT_ID` |
| `client_email` | `GOOGLE_CLIENT_EMAIL` |
| `client_id` | `GOOGLE_CLIENT_ID` |
| `private_key_id` | `GOOGLE_PRIVATE_KEY_ID` |
| `private_key` | `GOOGLE_PRIVATE_KEY` |

Private-key format (illustration only; replace with the complete key from your JSON):

```dotenv
GOOGLE_PRIVATE_KEY='-----BEGIN PRIVATE KEY-----\nYOUR_COMPLETE_KEY_CONTENT\n-----END PRIVATE KEY-----\n'
```

The standard Google token endpoint and service-account type are supplied by the app. The other JSON metadata fields are not required for this workflow.

Restart command from this project directory:

```powershell
.\start.ps1
```

`GOOGLE_SHEET_ID` changes the destination spreadsheet; `GOOGLE_SHEET_GID` changes its numeric tab ID (default `0`). `GOOGLE_DRIVE_FOLDER_ID` remains available as the default in the configuration API; the UI always starts with an empty folder field and requires a folder ID or link. Restart the app after changing destination settings. Credential values are reread on each new import. OS environment variables take precedence over `.env` if both are set.

Google references: [Service accounts and direct file sharing](https://developers.google.com/workspace/guides/create-credentials#service-account), [Create a service-account key](https://docs.cloud.google.com/iam/docs/keys-create-delete).

## Field mapping (columns A–O)

| Sheet header | PDF field / rule |
| --- | --- |
| AWB_NO | HAWB Number / H AWB Number |
| RECIPIENT_NAME | Name of the Consignee |
| RECIPIENT_COUNTRY | Country from Address of the Consignee, ISO alpha-2; UNITED STATES → US |
| PIECES | Number of Packages / Pieces / Bags / ULD |
| WEIGHT_KGS | Declared Weight (in Kgs), preserving decimals |
| COMMODITY_DESCRIPTION | Goods Description; multiple goods joined with `; ` |
| CLASS | CSBV_ prefix → CSB5; CSBIV_ prefix → CSB4 |
| INVOICE_NUMBER | Invoice Number |
| INVOICE_DATE | Invoice Date, DD-MM-YYYY |
| VALUE_OF_THE_SHIPMENT_IN_INR | FOB Value (In INR) |
| SB NUMBER | CSB Number, with layout whitespace removed |
| SHIPPING BILL NO | Final underscore-separated part of CSB Number, stored as text |
| SB_DATE | Second-last underscore-separated part of CSB Number, stored as four-character DDMM text |
| EGM NUMBER | EGM Number |
| EGM_DATE | EGM Date, DD-MM-YYYY |

The destination uses these 15 headers in A1:O1, in this order. If row 1 is empty, the app automatically adds them, even when records exist below it. Headers are styled in bold white text on dark green. Header punctuation/case differences are accepted; nonempty incorrect or reordered headers stop the import for review. When upgrading an older sheet, insert `SHIPPING BILL NO` and `SB_DATE` after `SB NUMBER`; ensure columns N/O contain `EGM NUMBER`/`EGM_DATE` respectively, including their matching data. Do not rename old EGM headers without moving their corresponding data.

New shipments are written explicitly to A:O, starting at row 2 for an empty sheet or immediately after the last occupied record row. Formatting and blank gaps do not determine the destination. Existing rows are not moved or overwritten. Formulas count as occupied cells even if their displayed results are empty. The app checks that the target row is empty before writing; use one app instance and avoid simultaneous external writes.

For `CSBV_DEL_2026-2027_0212_24952`, the new fields are `24952` and `0212` (2 December). For `CSBV_DEL_2026-2027_0512_17281`, they are `17281` and `0512` (5 December). `SB NUMBER` keeps the complete original number. `SB_DATE` is written as text using Sheets RAW input so its leading zero is retained; it is not converted into a spreadsheet date.

The sample extracts weight **0.73 kg**. The screenshot's **0** is not the declared weight. `CSBV_DEL_2026-2027_02` followed by `12_24952` is joined as `CSBV_DEL_2026-2027_0212_24952`.

## Import behavior and limits

- Reads directly contained PDFs; **Include subfolders** enables recursive traversal. Drive shortcuts are not followed. Drive list pagination and shared-drive flags are supported.
- One shipment and one distinct invoice per PDF. Multiple invoice/AWB values are rejected for review rather than assigned to the wrong shipment. The parser targets the ruled ECCS table layout in the supplied PDF. CSB4 classification is implemented, but a real CSB-IV PDF should be checked in a small import to verify its layout before a batch import.
- Missing required fields, unreadable PDFs, unsupported layouts, ambiguous countries, and scanned PDFs are reported per file. OCR is not included. Such files are not appended; other readable files continue.
- Duplicate identity is **AWB_NO + SB NUMBER**. Existing rows are read from the destination before importing. Matching shipments are not appended again, including repeats in the folder and subsequent runs after a restart. Existing rows with changed values are left intact for manual review.
- Only one import runs at a time in this app process; run a single instance for this workflow. Another app instance or an external writer can race the duplicate check.
- Text is written with Sheets `RAW` input so IDs keep their string values and PDF content cannot become spreadsheet formulas. Numeric weights/pieces/values are sent as numbers. Dates are DD-MM-YYYY text. Existing sheet number formats control their display; if weight appears rounded, increase the weight column's decimal places.
- An append error stops the job because Google may have saved the row before a response was lost. Check the sheet before retrying. On a new import, rows already saved are detected and skipped. Automatic write retries are intentionally disabled.
- Limits: 30 MB and 200 pages per PDF. Progress history retains the last 20 jobs in memory. The folder import does not save downloaded PDFs or shipment records to local files; extracted rows are saved to Google Sheets.
- Default binding is localhost for use on the accounts computer. Hosting for multiple staff requires authentication and an appropriate deployment configuration before exposing it to a network.

API references: [Drive folder queries](https://developers.google.com/workspace/drive/api/guides/search-files), [Sheets append](https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets.values/append).

## Data storage

- **Google Drive:** source PDFs remain in the selected folder. The importer reads them without moving or modifying them.
- **Google Sheets:** extracted shipment rows are saved here. The app reads existing AWB + CSB pairs into memory on each import to prevent duplicates; there is no local duplicate-tracking database.
- **Server memory:** the most recent 20 jobs hold counts, filenames, success/error messages, and extracted values. This is temporary tracking, not a database. A server restart clears it. There is no persistent local import log or database schema.
- **Browser storage:** `sessionStorage` keeps the active job ID for refresh recovery. The last folder is no longer saved; any folder remembered by the older UI is cleared on page load. Shipment rows and credentials are not stored in browser storage.
- **Local `.env`:** stores Google credentials and configuration. It is ignored by Git and is not served to the browser.
- **Console:** Uvicorn prints requests and the app prints unexpected error traces. The app does not configure a disk log; a hosting environment or manual output redirection may capture console output separately.

The final project excludes development tests, temporary sheet snapshots, PDF previews, and test caches. Python may recreate ordinary `__pycache__` folders when the app runs; these are compiled-code caches, not shipment storage.
