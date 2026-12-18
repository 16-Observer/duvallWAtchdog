"""Collectors for each public source on duvallwa.gov (a CivicPlus site).

Sources:
  * /352/Current-Development-Projects  -> project list (file no., name, address, status, folder)
  * Document Center folder API          -> each project's documents, grouped by stage subfolder
  * /AgendaCenter                        -> agendas, minutes, video for every board
  * Calendar RSS (Council/Boards/Commissions category) -> upcoming meetings
"""
import html as htmllib
import re
from datetime import datetime
from email.utils import parsedate_to_datetime

import lxml.html

from net import BASE, fetch_json, fetch_text

PROJECTS_PAGE = "/352/Current-Development-Projects"
TAB_KINDS = {0: "Land use", 1: "City project", 2: "Annexation", 3: "Archive"}
CAL_RSS = "/RSSFeed.aspx?ModID=58&CID=CouncilBoardCommissions-32"


def _clean(s):
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


# ---------------------------------------------------------------- projects
def projects():
    doc = lxml.html.fromstring(fetch_text(PROJECTS_PAGE))
    out, seen = [], set()
    for table in doc.xpath("//table"):
        tab = next((a.get("id") for a in table.iterancestors() if re.search(r"^tab.*_\d+$", a.get("id") or "")), None)
        if not tab:
            continue
        kind = TAB_KINDS.get(int(tab.rsplit("_", 1)[1]), "Other")
        for tr in table.xpath(".//tr")[1:]:
            cells = tr.xpath("./td")
            if len(cells) < 2:
                continue
            vals = [_clean(c.text_content()) for c in cells]
            file_no = vals[0]
            if not file_no or file_no.lower().startswith("file"):
                continue
            link = cells[0].xpath(".//a/@href")
            folder = None
            if link:
                m = re.search(r"DocumentCenter/Index/(\d+)", link[0])
                folder = int(m.group(1)) if m else None
            name = vals[1]
            address = vals[2] if len(vals) > 3 else ""
            status = vals[-1] if len(vals) >= 3 else ""
            pid = slugify(file_no.split("&")[0]) or slugify(name)
            if (pid, kind) in seen or (kind == "City project" and any(p["id"] == pid for p in out)):
                continue  # OC-24-3 appears in two tabs
            seen.add((pid, kind))
            out.append({
                "id": pid,
                "file_numbers": [f.strip() for f in re.split(r"&|,", file_no) if f.strip()],
                "name": name,
                "address": address,
                "status": status or ("Archived" if kind == "Archive" else ""),
                "kind": kind,
                "folder_id": folder,
                "folder_url": f"{BASE}/DocumentCenter/Index/{folder}" if folder else (BASE + link[0] if link and link[0].startswith("/") else (link[0] if link else None)),
            })
    return out


# The city removed /352/Current-Development-Projects in Dec 2026. Every project still has a folder
# under Document Center > "Planning Projects", so that tree is the fallback project list.
PLANNING_ROOT = 211
FOLDER_KINDS = {"_City Projects": "City project", "Annexations": "Annexation"}
CODE_FOLDER_RX = re.compile(r"comp(?:rehensive)? plan|title 14|code amend", re.I)
FILE_NO_RX = re.compile(r"\b(SPR|SU|CUP|SEPA|ANX|BLA|SAR|PP|FP|LLA|VAR|SHL|CA|OC|TIP)[- ]?(\d{2})[- ]?(\d{1,3})\b", re.I)


def project_folders():
    """[(folder_id, name, kind)] for every project folder under Planning Projects."""
    out = []
    for fid, name in _subfolders(PLANNING_ROOT):
        if name in FOLDER_KINDS:
            out += [(cid, cname, FOLDER_KINDS[name]) for cid, cname in _subfolders(fid)]
        elif CODE_FOLDER_RX.search(name):
            continue  # code / comprehensive plan amendments are tracked separately (zoning view)
        else:
            out.append((fid, name, "Land use"))
    return out


def code_amendment_folders():
    return [(fid, name) for fid, name in _subfolders(PLANNING_ROOT) if CODE_FOLDER_RX.search(name)]


def projects_from_folders(previous):
    """Project list rebuilt from Document Center folders, keeping what the old city list said.

    previous: last projects.json. Projects whose folder still exists keep their file numbers, address
    and status (the status is the city's last published one). New folders get a name and kind only;
    run.py fills in file numbers and a document-based status after reading the folder."""
    folders = project_folders()
    live = {fid for fid, _, _ in folders}
    norm = lambda n: re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)", "", n.lower()))
    from collections import Counter
    shared = Counter(p.get("folder_id") for p in previous)
    by_folder, by_name = {}, {}
    for p in previous:
        if p.get("folder_id"):
            by_folder.setdefault(p["folder_id"], p)
        # the old list sometimes pointed at a stale folder, or linked two projects to one folder
        if p.get("folder_id") not in live or shared[p.get("folder_id")] > 1:
            by_name.setdefault(norm(p["name"]), p)

    def name_match(name):
        n = norm(name)
        return next((p for k, p in by_name.items() if len(n) >= 6 and (k.startswith(n) or n.startswith(k))), None)
    out, used = [], set()
    for fid, name, kind in folders:
        old = name_match(name) or by_folder.get(fid)
        if old and old["id"] in used:
            old = by_folder.get(fid) if by_folder.get(fid) and by_folder[fid]["id"] not in used else None
        if old and old["id"] not in used:
            used.add(old["id"])
            out.append({**{k: old[k] for k in ("id", "file_numbers", "name", "address", "status", "kind")},
                        "folder_id": fid, "folder_url": f"{BASE}/DocumentCenter/Index/{fid}",
                        "status_source": "city list (removed Dec 2026)"})
            continue
        m = FILE_NO_RX.search(name)
        out.append({
            "id": slugify(m.group(0)) if m else slugify(name),
            "file_numbers": [m.group(0).upper()] if m else [],
            "name": re.sub(r"\s*\((?:[A-Z]{2,4}[- ]?\d[\d-]*)\)\s*$", "", name).strip(),
            "address": "",
            "status": "",
            "kind": kind,
            "folder_id": fid,
            "folder_url": f"{BASE}/DocumentCenter/Index/{fid}",
            "status_source": "documents",
            "from_folder": True,
        })
    # rows the old list had without a live folder (mostly archived) are kept as they were
    for p in previous:
        if p["id"] not in used and not any(o["id"] == p["id"] for o in out):
            out.append({**{k: p[k] for k in ("id", "file_numbers", "name", "address", "status", "kind", "folder_id", "folder_url")},
                        "status_source": "city list (removed Dec 2026)"})
    return out


# ---------------------------------------------------------- zoning code amendments page
ZONING_PAGE = "/536/Zoning-Code-Amendments"


def zoning_page():
    """The city's Zoning Code Amendments page: notices, timeline of council discussions, latest drafts."""
    doc = lxml.html.fromstring(fetch_text(ZONING_PAGE))
    doc.make_links_absolute(BASE)
    sections = []
    for sec in doc.xpath("//section[contains(@class,'widgetList')]"):
        head = _clean(" ".join(sec.xpath(".//header//text()"))).rstrip(":")
        items = []
        for li in sec.xpath(".//li"):
            text = _clean(li.text_content())
            m = re.search(rf"{MONTHS_RX}\s+\d{{1,2}},\s+\d{{4}}", text)
            date = datetime.strptime(m.group(0), "%B %d, %Y").date().isoformat() if m else None
            links = [{"text": _clean(a.text_content()) or _clean(a.get("aria-label")) or "link", "url": a.get("href")}
                     for a in li.xpath(".//a[@href]") if a.get("href", "").startswith("http") and "#docaccess" not in a.get("href")]
            items.append({"text": text, "date": date, "links": links})
        if items:
            sections.append({"heading": head, "items": items})
    notices = [_clean(h.text_content()) for h in doc.xpath("//div[contains(@class,'fr-view')]//h3")
               if re.search(r"notice|hearing|meeting", h.text_content(), re.I)]
    goals = [_clean(li.text_content()) for li in doc.xpath("//div[contains(@class,'fr-view')]//ul/li")]
    images = [{"alt": i.get("alt"), "url": i.get("src")} for i in doc.xpath("//div[contains(@class,'fr-view')]//img[@alt]")]
    return {"url": BASE + ZONING_PAGE, "sections": sections, "notices": notices, "goals": goals, "images": images}


MONTHS_RX = "(?:January|February|March|April|May|June|July|August|September|October|November|December)"


# ---------------------------------------------------------- document center
def _subfolders(folder_id):
    r = fetch_json(f"{BASE}/admin/DocumentCenter/Home/_AjaxLoadingReact?type=0",
                   {"value": str(folder_id), "expandTree": False, "loadSource": 7, "selectedFolder": folder_id})
    return [(int(x["Value"]), _clean(x["Text"])) for x in (r.get("Data") or [])]


def _documents(folder_id):
    form = {"folderId": folder_id, "getDocuments": 1, "imageRepo": "false", "renderMode": 0, "loadSource": 7,
            "requestingModuleID": 75, "searchString": "", "pageNumber": 1, "rowsPerPage": 500,
            "sortColumn": "DisplayName", "sortOrder": 0}
    r = fetch_json(f"{BASE}/Admin/DocumentCenter/Home/Document_AjaxBinding?renderMode=0&loadSource=7", form, as_form=True)
    return r.get("Documents") or []


def folder_tree(folder_id, path=(), depth=0):
    """All documents under a folder, each tagged with its subfolder path (= project stage)."""
    docs = []
    for d in _documents(folder_id):
        try:
            date = datetime.strptime(d.get("LastModifiedDateString") or "", "%b %d, %Y").date().isoformat()
        except ValueError:
            date = None
        docs.append({
            "id": d["ID"],
            "name": _clean(d["DisplayName"]),
            "url": BASE + d["URL"],
            "type": (d.get("FileType") or "").lower(),
            "size_kb": d.get("FileSize") or 0,
            "date": date,
            "folder": " / ".join(path) or "(top level)",
        })
    if depth < 3:
        for fid, name in _subfolders(folder_id):
            docs += folder_tree(fid, path + (name,), depth + 1)
    return docs


STAGES = [  # ordered; matched against folder path + document name
    ("Application", r"applica|submittal|narrative"),
    ("Complete application", r"complete"),
    ("Notice of application", r"notice of application|\bnoa\b"),
    ("SEPA", r"sepa|\bdns\b|\bmdns\b|environmental"),
    ("Design review", r"design review"),
    ("Public hearing", r"hearing"),
    ("Decision", r"notice of decision|\bnod\b|decision"),
    ("Appeal", r"appeal"),
]


def _match_stage(text):
    best = None
    for i, (_, rx) in enumerate(STAGES):
        if re.search(rx, text.lower()):
            best = i
    return best


def stage_of(doc):
    """The city files documents in stage-named subfolders; trust the folder first."""
    if doc["folder"] != "(top level)":
        s = _match_stage(doc["folder"].split(" / ")[0])
        if s is not None:
            return s
    return _match_stage(doc["name"])


# ------------------------------------------------------------ agenda center
def agenda_center():
    doc = lxml.html.fromstring(fetch_text("/AgendaCenter"))
    out = []
    if True:
        for row in doc.xpath("//tr[contains(@class,'catAgendaRow')]"):
            h2 = row.xpath("preceding::h2[1]")  # category heading that owns this table
            body = _clean(h2[0].text_content()) if h2 else "Unknown"
            # the row id (_MMDDYYYY-ID) moved from the agenda link to the <h3> in Nov 2026; accept either
            ids = row.xpath(".//h3/@id | .//a[@name]/@id")
            m = next((re.match(r"_?(\d{2})(\d{2})(\d{4})-(\d+)$", i) for i in ids if re.match(r"_?\d{8}-\d+$", i)), None)
            if not m:
                continue
            key = f"_{m.group(1)}{m.group(2)}{m.group(3)}-{m.group(4)}"
            date = f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
            title_a = row.xpath(".//p/a[contains(@href,'/ViewFile/Agenda/')]")
            title = _clean(title_a[0].text_content()) if title_a else f"{body} Agenda"
            minutes = row.xpath(".//td[contains(@class,'minutes')]//a/@href")
            media = row.xpath(".//td[contains(@class,'media')]//a/@href")
            packet = row.xpath(".//a[contains(@href,'packet=true')]/@href")
            posted = _clean(" ".join(row.xpath(".//h3//text()")))
            posted = posted.split("Posted", 1)[1].strip() if "Posted" in posted else ""
            out.append({
                "id": key.lstrip("_"),
                "body": body,
                "date": date,
                "title": title,
                "posted": posted,
                "agenda_url": f"{BASE}/AgendaCenter/ViewFile/Agenda/{key}",
                "packet_url": BASE + packet[0] if packet else None,
                "minutes_url": BASE + minutes[0] if minutes and minutes[0].startswith("/") else (minutes[0] if minutes else None),
                "video_url": media[0] if media else None,
            })
    # de-dup (a row can appear once per category only, but be safe)
    uniq = {a["id"]: a for a in out}
    return sorted(uniq.values(), key=lambda a: a["date"], reverse=True)


# ---------------------------------------------------------------- calendar
def upcoming_meetings():
    x = fetch_text(CAL_RSS)
    out = []
    for item in re.findall(r"(?s)<item>(.*?)</item>", x):
        def tag(t):
            m = re.search(rf"(?s)<{t}>(.*?)</{t}>", item)
            return _clean(htmllib.unescape(m.group(1))) if m else ""
        title = tag("title")
        if re.search(r"closed|holiday", title, re.I):
            continue
        dates, times = tag("calendarEvent:EventDates"), tag("calendarEvent:EventTimes")
        try:
            day = datetime.strptime(dates, "%B %d, %Y").date()
        except ValueError:
            continue
        start = end = None
        tm = re.match(r"(\d{1,2}:\d{2} [AP]M)\s*-\s*(\d{1,2}:\d{2} [AP]M)", times)
        if tm:
            start = datetime.combine(day, datetime.strptime(tm.group(1), "%I:%M %p").time()).isoformat()
            end = datetime.combine(day, datetime.strptime(tm.group(2), "%I:%M %p").time()).isoformat()
        out.append({
            "id": re.search(r"detail/(\d+)", tag("link")).group(1) if re.search(r"detail/(\d+)", tag("link")) else tag("link"),
            "title": title,
            "canceled": bool(re.search(r"cancel", title, re.I)),
            "date": day.isoformat(),
            "start": start,
            "end": end,
            "location": tag("calendarEvent:Location"),
            "url": tag("link"),
        })
    return sorted(out, key=lambda m: m["start"] or m["date"])


# --------------------------------------------------------- public records (NextRequest)
NEXTREQUEST = "https://duvallwa.nextrequest.com"


def _nr_json(path):
    import json as _json
    from net import fetch
    return _json.loads(fetch(NEXTREQUEST + path, headers={"Accept": "application/json"}))


def records_requests(max_pages=60):
    """Every published request on Duvall's NextRequest portal, minus police requests.

    Police requests routinely contain victims' names, birthdates and home addresses, so they are
    dropped here and never stored. requester_name is never stored for any request."""
    out = []
    for page in range(1, max_pages + 1):
        d = _nr_json(f"/client/requests?page_number={page}")
        rows = d.get("requests") or []
        if not rows:
            break
        for r in rows:
            dept = r.get("department_names") or ""
            if "police" in dept.lower():
                continue
            text = re.sub(r"<[^>]+>", " ", htmllib.unescape(r.get("request_text") or ""))
            out.append({
                "id": r["id"],
                "date": datetime.strptime(r["request_date"], "%m/%d/%Y").date().isoformat() if r.get("request_date") else None,
                "due": datetime.strptime(r["due_date"], "%m/%d/%Y").date().isoformat() if r.get("due_date") else None,
                "state": r.get("request_state"),
                "department": dept,
                "text": _clean(text),
                "url": NEXTREQUEST + (r.get("request_path") or f"/requests/{r['id']}"),
            })
    return out


def request_documents(request_id):
    d = _nr_json(f"/client/request_documents?request_id={request_id}")
    docs = []
    for x in d.get("documents") or []:
        if (x.get("visibility") or "").lower() != "public":
            continue
        url = x.get("asset_url") or ""
        docs.append({
            "title": x.get("title"),
            "url": ("https:" + url) if url.startswith("//") else (url or NEXTREQUEST + (x.get("document_scan") or {}).get("document_path", "")),
            "uploaded": (x.get("upload_date") or "").replace("Uploaded: ", ""),
        })
    return docs
