"""Service-account access to Drive and the configured existing Google Sheet."""
from __future__ import annotations

import re
from urllib.parse import quote, urlparse, parse_qs

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
import requests

from app.extractor import HEADERS, Shipment, label
from app.settings import credentials_configured, service_account_info, settings

_config = settings()
SPREADSHEET_ID = _config.get("GOOGLE_SHEET_ID") or "1au0ezdaEWUNvjTauVbEMbWoVppnV5KtbhvPN4Zy5pRo"
SHEET_GID = int(_config.get("GOOGLE_SHEET_GID") or "0")
DEFAULT_FOLDER = _config.get("GOOGLE_DRIVE_FOLDER_ID")
del _config
MAX_PDF_BYTES = 30 * 1024 * 1024
SCOPES = ["https://www.googleapis.com/auth/drive.readonly", "https://www.googleapis.com/auth/spreadsheets"]


class GoogleError(RuntimeError):
    pass


def google_error_message(response: requests.Response, service: str) -> str:
    """Explain API failures without exposing tokens or raw response bodies."""
    try:
        error = response.json().get("error", {})
    except (ValueError, AttributeError):
        error = {}
    if not isinstance(error, dict):
        error = {}
    entries = (error.get("errors") or []) + (error.get("details") or [])
    reasons = {entry.get("reason") for entry in entries if isinstance(entry, dict)}
    reasons = {reason for reason in reasons if isinstance(reason, str)
               and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", reason)}
    suffix = f" ({', '.join(sorted(reasons))})" if reasons else ""
    if response.status_code == 401:
        return f"{service} authentication failed. Check the service-account credentials."
    if response.status_code == 429 or reasons & {
        "rateLimitExceeded", "userRateLimitExceeded", "dailyLimitExceeded", "quotaExceeded",
        "downloadQuotaExceeded", "RATE_LIMIT_EXCEEDED", "QUOTA_EXCEEDED",
    }:
        return f"{service} quota or rate limit exceeded{suffix}. Try again later."
    if reasons & {"accessNotConfigured", "SERVICE_DISABLED", "API_DISABLED"}:
        return f"{service} API is disabled for the credential project{suffix}. Enable it in Google Cloud Console."
    if reasons & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return f"{service} rejected the token's API scopes{suffix}. Check the app's Google API scope configuration."
    if response.status_code == 403:
        if reasons & {"domainPolicy", "ORG_RESTRICTION_VIOLATION"}:
            return f"{service} is blocked by a Workspace or organization policy{suffix}. Ask your administrator to review access."
        if service == "Google Sheets":
            return f"Google Sheets denied the request{suffix}. Share the destination spreadsheet with GOOGLE_CLIENT_EMAIL as Editor and check protected ranges."
        if service == "Google Drive PDF download":
            return f"Google Drive denied this PDF download{suffix}. Check this file's sharing and ask its owner to review download permissions."
        return f"Google Drive denied access{suffix}. Share the source folder with GOOGLE_CLIENT_EMAIL as Viewer."
    if response.status_code == 404:
        return f"{service} resource was not found or is not accessible to the service account."
    return f"{service} returned HTTP {response.status_code}{suffix}. Check the sheet before retrying an append."


def folder_id(value: str) -> str:
    value = value.strip()
    if value.startswith("https://"):
        url = urlparse(value)
        if url.hostname != "drive.google.com":
            raise ValueError("Use a Google Drive folder link or folder ID.")
        match = re.search(r"/folders/([\w-]+)", url.path)
        value = match[1] if match else parse_qs(url.query).get("id", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", value):
        raise ValueError("Invalid Google Drive folder ID.")
    return value


class GoogleClient:
    def __init__(self):
        if not credentials_configured():
            raise GoogleError("Google is not connected. Fill the Google credentials in .env; see README.md.")
        try:
            credentials = service_account.Credentials.from_service_account_info(service_account_info(), scopes=SCOPES)
        except Exception:
            raise GoogleError("Cannot load Google credentials from .env. Check the service-account values and private key.") from None
        self.session = AuthorizedSession(credentials)
        self.title: str | None = None
        self.keys: set[tuple] = set()
        self.next_row = 2
        self.row_count = 0

    def style_header(self):
        self.request("POST", self.base + ":batchUpdate", json={"requests": [
            {"repeatCell": {"range": {"sheetId": SHEET_GID, "startRowIndex": 0,
                                      "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 15},
                            "cell": {"userEnteredFormat": {
                                "backgroundColor": {"red": 0.145, "green": 0.275, "blue": 0.216},
                                "textFormat": {"bold": True, "fontFamily": "Arial", "fontSize": 10,
                                               "foregroundColor": {"red": 1, "green": 1, "blue": 1}},
                                "verticalAlignment": "MIDDLE", "horizontalAlignment": "CENTER",
                                "wrapStrategy": "WRAP"}}, "fields": "userEnteredFormat"}},
            {"updateDimensionProperties": {"range": {"sheetId": SHEET_GID, "dimension": "ROWS",
                                                     "startIndex": 0, "endIndex": 1},
                                           "properties": {"pixelSize": 60}, "fields": "pixelSize"}},
        ]})

    def request(self, method: str, url: str, **kwargs):
        try:
            response = self.session.request(method, url, timeout=(15, 90), **kwargs)
        except requests.RequestException as exc:
            raise GoogleError("Google request failed. If this was an append, check the sheet before retrying.") from exc
        if not response.ok:
            if url.startswith("https://sheets.googleapis.com/"):
                service = "Google Sheets"
            elif kwargs.get("params", {}).get("alt") == "media":
                service = "Google Drive PDF download"
            else:
                service = "Google Drive"
            message = google_error_message(response, service)
            response.close()
            raise GoogleError(message)
        return response

    def list_pdfs(self, root: str, recursive: bool = False) -> list[dict]:
        root = folder_id(root)
        metadata = self.request("GET", f"https://www.googleapis.com/drive/v3/files/{root}",
                                params={"fields": "id,mimeType", "supportsAllDrives": "true"}).json()
        if metadata.get("mimeType") != "application/vnd.google-apps.folder":
            raise GoogleError("The supplied Drive ID is not a folder.")
        pending, seen, files = [root], set(), []
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            token = None
            while True:
                params = {"q": f"'{current}' in parents and trashed = false",
                          "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,size)", "pageSize": 1000,
                          "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
                if token:
                    params["pageToken"] = token
                payload = self.request("GET", "https://www.googleapis.com/drive/v3/files", params=params).json()
                if payload.get("incompleteSearch"):
                    raise GoogleError("Drive returned an incomplete folder listing. Retry with a narrower folder.")
                for item in payload.get("files", []):
                    if item["mimeType"] == "application/pdf":
                        files.append(item)
                    elif recursive and item["mimeType"] == "application/vnd.google-apps.folder":
                        pending.append(item["id"])
                token = payload.get("nextPageToken")
                if not token:
                    break
        return sorted({item["id"]: item for item in files}.values(), key=lambda f: (f["name"], f["id"]))

    def download(self, file: dict) -> bytes:
        if int(file.get("size", 0)) > MAX_PDF_BYTES:
            raise GoogleError("PDF exceeds the 30 MB limit.")
        with self.request("GET", f"https://www.googleapis.com/drive/v3/files/{file['id']}",
                          params={"alt": "media", "supportsAllDrives": "true"}, stream=True) as response:
            chunks, size = [], 0
            for chunk in response.iter_content(64 * 1024):
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise GoogleError("PDF exceeds the 30 MB limit.")
                chunks.append(chunk)
        return b"".join(chunks)

    @property
    def base(self):
        return f"https://sheets.googleapis.com/v4/spreadsheets/{SPREADSHEET_ID}"

    def range_url(self, address: str) -> str:
        title = (self.title or "").replace("'", "''")
        return f"{self.base}/values/{quote(chr(39) + title + chr(39) + '!' + address, safe='')}"

    @staticmethod
    def key(row: list) -> tuple:
        def compact(value):
            return re.sub(r"\s+", "", str(value)).upper()
        return (compact(row[HEADERS.index("AWB_NO")]), compact(row[HEADERS.index("SB NUMBER")]))

    def prepare_sheet(self):
        metadata = self.request("GET", self.base, params={"fields": "sheets.properties"}).json()
        sheet = next((s["properties"] for s in metadata.get("sheets", []) if s["properties"]["sheetId"] == SHEET_GID), None)
        if not sheet:
            raise GoogleError(f"Sheet tab gid={SHEET_GID} was not found.")
        self.title = sheet["title"]
        grid = sheet.get("gridProperties", {})
        self.row_count = grid.get("rowCount", 1000)
        if grid.get("columnCount", 15) < 15:
            self.request("POST", self.base + ":batchUpdate", json={"requests": [{
                "appendDimension": {"sheetId": SHEET_GID, "dimension": "COLUMNS",
                                    "length": 15 - grid["columnCount"]}}]})
        if self.row_count < 2:
            self.request("POST", self.base + ":batchUpdate", json={"requests": [{
                "appendDimension": {"sheetId": SHEET_GID, "dimension": "ROWS", "length": 2 - self.row_count}}]})
            self.row_count = 2
        header = self.request("GET", self.range_url("A1:O1"), params={"valueRenderOption": "FORMULA"}).json().get("values", [])
        if not header or not any(str(value).strip() for value in header[0]):
            self.request("PUT", self.range_url("A1:O1"), params={"valueInputOption": "RAW"},
                         json={"values": [HEADERS]})
        elif [label(h) for h in header[0]] != [label(h) for h in HEADERS]:
            raise GoogleError("Sheet columns A:O do not match the required 15 headers. Add SHIPPING BILL NO and SB_DATE after SB NUMBER; columns N/O must be EGM NUMBER/EGM_DATE. Check README.md; existing data was preserved.")
        self.style_header()
        rows = self.request("GET", self.range_url("A2:O"), params={"valueRenderOption": "UNFORMATTED_VALUE"}).json().get("values", [])
        self.keys = {self.key(row) for row in rows if len(row) > 10 and row[0] and row[10]}
        # Formula rendering also counts formulas whose displayed result is empty.
        occupied = self.request("GET", self.range_url("A2:O"), params={"valueRenderOption": "FORMULA"}).json().get("values", [])
        self.next_row = max((index + 3 for index, row in enumerate(occupied)
                             if any(value not in ("", None) for value in row)), default=2)

    def append(self, shipment: Shipment) -> bool:
        row = shipment.row()
        key = self.key(row)
        if key in self.keys:
            return False
        if self.next_row > self.row_count:
            growth = max(100, self.next_row - self.row_count)
            self.request("POST", self.base + ":batchUpdate", json={"requests": [{
                "appendDimension": {"sheetId": SHEET_GID, "dimension": "ROWS", "length": growth}}]})
            self.row_count += growth
        target = self.range_url(f"A{self.next_row}:O{self.next_row}")
        occupied = self.request("GET", target, params={"valueRenderOption": "FORMULA"}).json().get("values", [])
        if any(value not in ("", None) for existing in occupied for value in existing):
            raise GoogleError("The next shipment row was changed by another writer. Run the import again to refresh the sheet position.")
        # RAW preserves identifier strings and prevents PDF text becoming formulas.
        # Write the exact row instead of relying on Sheets' inferred table location.
        result = self.request("PUT", target,
                              params={"valueInputOption": "RAW"},
                              json={"majorDimension": "ROWS", "values": [row]}).json()
        if result.get("updatedRows") != 1:
            raise GoogleError("Append could not be verified. Check the sheet before retrying.")
        self.keys.add(key)
        self.next_row += 1
        return True

    def close(self):
        self.session.close()
