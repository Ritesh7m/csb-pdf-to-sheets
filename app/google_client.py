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

    def request(self, method: str, url: str, **kwargs):
        try:
            response = self.session.request(method, url, timeout=(15, 90), **kwargs)
        except requests.RequestException as exc:
            raise GoogleError("Google request failed. If this was an append, check the sheet before retrying.") from exc
        if not response.ok:
            messages = {401: "Google authentication failed.", 403: "Google denied access. Enable Drive/Sheets APIs and share the folder and sheet with the service account.",
                        404: "Folder or sheet not found, or not shared with the service account.", 429: "Google API quota exceeded. Try again later."}
            raise GoogleError(messages.get(response.status_code, f"Google returned HTTP {response.status_code}. Check the sheet before retrying an append."))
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
        return (compact(row[0]), compact(row[10]))

    def prepare_sheet(self):
        metadata = self.request("GET", self.base, params={"fields": "sheets.properties"}).json()
        sheet = next((s["properties"] for s in metadata.get("sheets", []) if s["properties"]["sheetId"] == SHEET_GID), None)
        if not sheet:
            raise GoogleError(f"Sheet tab gid={SHEET_GID} was not found.")
        self.title = sheet["title"]
        header = self.request("GET", self.range_url("A1:M1")).json().get("values", [])
        if not header:
            # Never overwrite a sheet with data below an empty header.
            occupied = self.request("GET", self.range_url("A:M")).json().get("values", [])
            if occupied:
                raise GoogleError("The header row is empty but the sheet contains data. Add the required headers first.")
            self.request("PUT", self.range_url("A1:M1"), params={"valueInputOption": "RAW"},
                         json={"values": [HEADERS]})
        elif [label(h) for h in header[0]] != [label(h) for h in HEADERS]:
            raise GoogleError("Sheet columns A:M do not match the required 13 headers. Check README.md; existing data was preserved.")
        rows = self.request("GET", self.range_url("A2:M"), params={"valueRenderOption": "UNFORMATTED_VALUE"}).json().get("values", [])
        self.keys = {self.key(row) for row in rows if len(row) > 10 and row[0] and row[10]}

    def append(self, shipment: Shipment) -> bool:
        row = shipment.row()
        key = self.key(row)
        if key in self.keys:
            return False
        # RAW preserves identifier strings and prevents PDF text becoming formulas.
        result = self.request("POST", self.range_url("A:M") + ":append",
                              params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                              json={"majorDimension": "ROWS", "values": [row]}).json()
        if result.get("updates", {}).get("updatedRows") != 1:
            raise GoogleError("Append could not be verified. Check the sheet before retrying.")
        self.keys.add(key)
        return True

    def close(self):
        self.session.close()
