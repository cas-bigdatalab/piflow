"""Rate-limited official PUG REST / E-utilities access, using only stdlib HTTP."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

PUG = "https://pubchem.ncbi.nlm.nih.gov/rest/pug/"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


class APIError(Exception):
    def __init__(self, message, status=None, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


class IncompleteResult(Exception):
    pass


@dataclass
class Response:
    status: int
    body: bytes
    headers: dict = field(default_factory=dict)


def http_transport(method, url, data, headers, timeout):
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return Response(response.status, response.read(), dict(response.headers))
    except urllib.error.HTTPError as exc:
        return Response(exc.code, exc.read(), dict(exc.headers))


class Client:
    def __init__(self, transport=http_transport, sleep=time.sleep, clock=time.monotonic, timeout=45, attempts=4, progress=None):
        self.transport, self.sleep, self.clock = transport, sleep, clock
        self.timeout, self.attempts, self.progress = timeout, attempts, progress
        self.interval, self.next_at, self.requests = 0.5, 0.0, 0

    def request(self, base, path, parameters=None, form=None):
        if base not in (PUG, EUTILS):
            raise ValueError("Only official PubChem and NCBI API origins are supported")
        url = base + path
        if parameters:
            url += "?" + urllib.parse.urlencode(parameters)
        data = urllib.parse.urlencode(form).encode("utf-8") if form is not None else None
        method = "POST" if form is not None else "GET"
        headers = {"User-Agent": "pubchem-download-skill/0.1 (+https://pubchem.ncbi.nlm.nih.gov/docs/pug-rest)", "Accept": "application/json"}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        for attempt in range(self.attempts):
            delay = self.next_at - self.clock()
            if delay > 0:
                self.sleep(delay)
            self.next_at = self.clock() + self.interval
            self.requests += 1
            if self.progress:
                self.progress(f"{method} {path} (request {self.requests})")
            try:
                response = self.transport(method, url, data, headers, self.timeout)
            except (urllib.error.URLError, OSError) as exc:
                if attempt + 1 == self.attempts:
                    raise APIError(f"Network request failed after {self.attempts} attempts: {exc}") from exc
                self.sleep(2 ** (attempt + 1))
                continue
            response_headers = {k.casefold(): str(v) for k, v in response.headers.items()}
            throttle = response_headers.get("x-throttling-control", "").casefold()
            for color, interval in (("yellow", 1.0), ("red", 2.0), ("black", 5.0)):
                if color in throttle:
                    self.interval = max(self.interval, interval)
            self.next_at = max(self.next_at, self.clock() + self.interval)
            try:
                def reject_constant(value):
                    raise ValueError(f"Non-finite JSON number: {value}")
                payload = json.loads(response.body.decode("utf-8-sig"), parse_constant=reject_constant)
            except (ValueError, UnicodeError):
                payload = None
            if response.status in (429, 500, 502, 503, 504) and attempt + 1 < self.attempts:
                wait = float(2 ** (attempt + 1))
                retry = response_headers.get("retry-after")
                if retry:
                    try:
                        wait = max(wait, float(retry))
                    except ValueError:
                        try:
                            wait = max(wait, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                        except (ValueError, TypeError):
                            pass
                if wait > 60:
                    raise APIError(f"Service requests a retry after {wait:.0f} seconds; retry this command later", response.status)
                self.sleep(wait)
                continue
            fault = payload.get("Fault", {}) if isinstance(payload, dict) else {}
            if response.status >= 400 or fault:
                message = fault.get("Message") or f"HTTP {response.status}; service did not return a successful JSON response"
                raise APIError(message, response.status, fault.get("Code"))
            if not isinstance(payload, dict):
                raise APIError("Expected a JSON object from the API; received an HTML, empty or invalid response", response.status)
            return payload
        raise APIError("Request attempts exhausted")

    def structure_search(self, structure, limit, cachekey=None):
        operation = "fastsimilarity_2d" if structure.mode == "similarity" else "fast" + structure.mode
        parameters = {"MaxRecords": limit}
        if cachekey:
            parameters["cachekey"] = cachekey
        if structure.mode == "similarity":
            parameters["Threshold"] = structure.threshold
        else:
            parameters.update(structure.options.api_parameters())
        try:
            payload = self.request(PUG, f"compound/{operation}/{structure.format}/cids/JSON", parameters, {structure.format: structure.value})
        except APIError as exc:
            if exc.status == 404 and exc.code == "PUGREST.NotFound":
                return []
            raise
        started = self.clock()
        while "Waiting" in payload:
            if self.clock() - started > 120:
                raise APIError("PubChem queued search did not finish within 120 seconds")
            key = str(payload["Waiting"].get("ListKey", ""))
            if not key.isdigit():
                raise APIError("Invalid PubChem waiting response")
            self.sleep(2)
            try:
                payload = self.request(PUG, f"compound/listkey/{key}/cids/JSON")
            except APIError as exc:
                if exc.status == 404 and exc.code == "PUGREST.NotFound":
                    return []
                raise
        values = payload.get("IdentifierList", {}).get("CID")
        if not isinstance(values, list) or any(type(v) is not int or v <= 0 for v in values):
            raise APIError("PubChem did not return a valid CID list")
        return list(dict.fromkeys(values))

    def upload_cache(self, cids):
        payload = self.request(PUG, "compound/cid/cids/JSON", {"list_return": "cachekey"}, {"cid": ",".join(map(str, cids))})
        result = payload.get("IdentifierList", {})
        if not result.get("CacheKey") or int(result.get("Size", -1)) != len(cids):
            raise APIError("PubChem could not cache the complete property-selected CID list")
        return result["CacheKey"]

    def property_search(self, term):
        payload = self.request(EUTILS, "esearch.fcgi", {"db": "pccompound", "term": term, "retmode": "json", "retmax": 0, "usehistory": "y", "tool": "pubchem-download-skill"})
        result = self._esearch_result(payload)
        count = int(result["count"])
        if count and (not result.get("webenv") or not result.get("querykey")):
            raise APIError("NCBI did not return a history handle for stable pagination")
        return {"count": count, "webenv": result.get("webenv"), "querykey": result.get("querykey"), "term": term, "translation": result.get("querytranslation")}

    def property_ids(self, history, limit):
        maximum = min(history["count"], limit)
        seen = set()
        offset = 0
        while offset < maximum:
            count = min(5000, maximum - offset)
            payload = self.request(EUTILS, "esearch.fcgi", {"db": "pccompound", "term": "#" + history["querykey"], "WebEnv": history["webenv"], "usehistory": "y", "retmode": "json", "retmax": count, "retstart": offset, "tool": "pubchem-download-skill"})
            result = self._esearch_result(payload)
            ids = result.get("idlist")
            if not isinstance(ids, list) or len(ids) != count:
                raise APIError("Incomplete Entrez CID page; refusing to silently omit records")
            values = []
            for raw in ids:
                if not str(raw).isdigit() or int(raw) <= 0 or int(raw) in seen:
                    raise APIError("Invalid or duplicate CID in Entrez pagination")
                seen.add(int(raw))
                values.append(int(raw))
            offset += len(values)
            yield values

    @staticmethod
    def _esearch_result(payload):
        result = payload.get("esearchresult", {})
        if payload.get("error") or result.get("error") or result.get("errorlist") or "count" not in result:
            raise APIError(f"Entrez query failed: {payload}")
        return result

    def properties(self, cids, fields):
        tags = ",".join(fields)
        payload = self.request(PUG, f"compound/cid/property/{tags}/JSON", form={"cid": ",".join(map(str, cids))})
        rows = payload.get("PropertyTable", {}).get("Properties")
        if not isinstance(rows, list):
            raise APIError("PubChem returned no property table")
        found = {}
        for row in rows:
            if not isinstance(row, dict) or type(row.get("CID")) is not int or row["CID"] not in cids or row["CID"] in found:
                raise APIError("Invalid, unexpected or duplicate CID in property table")
            if "SMILES" not in row and "IsomericSMILES" in row:
                row["SMILES"] = row["IsomericSMILES"]
            if "ConnectivitySMILES" not in row and "CanonicalSMILES" in row:
                row["ConnectivitySMILES"] = row["CanonicalSMILES"]
            found[row["CID"]] = row
        if set(found) != set(cids):
            raise APIError("Incomplete PubChem property batch; no complete CSV can be published")
        return [found[cid] for cid in cids]
