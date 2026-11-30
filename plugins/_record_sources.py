"""Curated public-record routes. Court homepages are routes, not case databases.

Reviewed against OSINT Framework's Public Records branch on 2026-11-26.
See docs/public-records.md for provenance and coverage limitations.
"""
from urllib.parse import urlsplit


# code | name | official court entry point
_STATES = """AL|Alabama|https://judicial.alabama.gov/
AK|Alaska|https://courts.alaska.gov/
AZ|Arizona|https://www.azcourts.gov/
AR|Arkansas|https://www.arcourts.gov/
CA|California|https://courts.ca.gov/
CO|Colorado|https://www.coloradojudicial.gov/
CT|Connecticut|https://www.jud.ct.gov/
DE|Delaware|https://courts.delaware.gov/
DC|District of Columbia|https://www.dccourts.gov/
FL|Florida|https://www.flcourts.gov/
GA|Georgia|https://georgiacourts.gov/
HI|Hawaii|https://www.courts.state.hi.us/
ID|Idaho|https://isc.idaho.gov/
IL|Illinois|https://www.illinoiscourts.gov/
IN|Indiana|https://www.in.gov/courts/
IA|Iowa|https://www.iowacourts.gov/
KS|Kansas|https://kscourts.gov/
KY|Kentucky|https://www.kycourts.gov/
LA|Louisiana|https://www.lasc.org/
ME|Maine|https://www.courts.maine.gov/
MD|Maryland|https://www.mdcourts.gov/
MA|Massachusetts|https://www.mass.gov/orgs/massachusetts-court-system
MI|Michigan|https://www.courts.michigan.gov/
MN|Minnesota|https://www.mncourts.gov/
MS|Mississippi|https://courts.ms.gov/
MO|Missouri|https://www.courts.mo.gov/
MT|Montana|https://courts.mt.gov/
NE|Nebraska|https://supremecourt.nebraska.gov/
NV|Nevada|https://nvcourts.gov/
NH|New Hampshire|https://www.courts.nh.gov/
NJ|New Jersey|https://www.njcourts.gov/
NM|New Mexico|https://www.nmcourts.gov/
NY|New York|https://www.nycourts.gov/e-courts
NC|North Carolina|https://www.nccourts.gov/
ND|North Dakota|https://www.ndcourts.gov/
OH|Ohio|https://www.supremecourt.ohio.gov/
OK|Oklahoma|https://www.oscn.net/
OR|Oregon|https://www.courts.oregon.gov/
PA|Pennsylvania|https://ujsportal.pacourts.us/CaseSearch
RI|Rhode Island|https://www.courts.ri.gov/
SC|South Carolina|https://www.sccourts.org/
SD|South Dakota|https://ujs.sd.gov/
TN|Tennessee|https://www.tncourts.gov/
TX|Texas|https://www.txcourts.gov/
UT|Utah|https://www.utcourts.gov/
VT|Vermont|https://www.vtcourts.gov/
VA|Virginia|https://www.vacourts.gov/
WA|Washington|https://www.courts.wa.gov/
WV|West Virginia|https://www.courtswv.gov/
WI|Wisconsin|https://www.wicourts.gov/
WY|Wyoming|https://www.wyocourts.gov/"""

STATES = {code: (name, url) for code, name, url in
          (line.split("|") for line in _STATES.splitlines())}


def normalize_state(value):
    text = str(value or "").strip()
    if text.lower() in ("", "us", "usa", "u.s.", "nationwide", "federal", "all"):
        return ""
    if text.upper() in STATES:
        return text.upper()
    for code, (name, _) in STATES.items():
        if name.lower() == text.lower():
            return code
    raise ValueError("Use a U.S. state name or two-letter code (or DC); omit state for nationwide.")


def source(id, name, category, url, domains, access, note, state="", mode="indexed"):
    return dict(id=id, name=name, category=category, url=url, domains=domains,
                access=access, note=note, state=state, mode=mode)


SOURCES = [
    source("courtlistener", "CourtListener opinions", "court", "https://www.courtlistener.com/",
           ["courtlistener.com"], "Free nonprofit archive; optional API token",
           "Opinions, not a complete trial-case index. State scope in web search is textual, not a court filter."),
    source("recap", "RECAP federal cases and filings", "court", "https://www.courtlistener.com/recap/",
           ["courtlistener.com"], "Free nonprofit archive; optional API token",
           "Only archived filings and dockets; missing records may still exist in PACER."),
    source("pacer", "PACER federal case locator", "court", "https://pacer.uscourts.gov/find-case",
           [], "Account required; fees may apply", "Official federal dockets. Manual search only; Nova never purchases records.", mode="manual"),
    source("govinfo-courts", "GovInfo court opinions and U.S. Reports", "court", "https://www.govinfo.gov/app/collection/USCOURTS",
           ["govinfo.gov"], "Free official federal publications", "Selected federal court opinions and Supreme Court reports, not a complete docket index."),
    source("justia", "Justia case law", "court", "https://law.justia.com/",
           ["law.justia.com"], "Free third-party case law", "Federal and state opinions; confirm against the issuing court. Not a trial-case index."),
    source("govinfo", "GovInfo federal publications", "government", "https://www.govinfo.gov/",
           ["govinfo.gov"], "Free public access", "Federal publications and selected court opinions; not all dockets."),
    source("sec", "SEC EDGAR company filings", "business", "https://www.sec.gov/edgar/search/",
           ["sec.gov"], "Free public access", "SEC filings, not every business or state incorporation record."),
    source("fec", "Federal Election Commission", "campaign", "https://www.fec.gov/data/",
           ["fec.gov"], "Free public access", "Federal campaign finance. State and local filings are separate."),
    source("archives", "National Archives catalog", "government", "https://catalog.archives.gov/",
           ["archives.gov"], "Free catalog; some records require a request", "Historical federal records; catalog descriptions may lack digitized documents."),
    source("foia", "FOIA agency directory", "government", "https://www.foia.gov/agency-search.html",
           [], "Public directory; requests may have fees", "Find the federal custodian for records not posted online. No requests are submitted.", mode="manual"),
]

for code, (name, url) in STATES.items():
    SOURCES.append(source(
        "courts-" + code.lower(), name + " official courts", "court", url,
        [urlsplit(url).hostname.removeprefix("www.")],
        "Public entry point; case portal access varies",
        "Route to state/local courts. Indexed pages only; individual case searches may need a separate portal, CAPTCHA, account or fee.",
        state=code,
    ))

CATEGORIES = ("court", "business", "property", "campaign", "government")


def local_source(category, state, county):
    """Discovery query, explicitly distinguished from a record database."""
    place = " ".join(x for x in (county, STATES[state][0] if state else "United States") if x)
    terms = {
        "court": "court clerk case search docket",
        "business": "secretary of state business entity search",
        "property": "county assessor recorder property deed search",
        "campaign": "elections campaign finance disclosure search",
        "government": "public records open data records request",
    }
    return source("local-directory", place + " official source discovery", category,
                  "https://www.usa.gov/courts" if category == "court" else "https://www.usa.gov/",
                  [], "Indexed government pages; not a database search",
                  "Find the responsible agency, then use its official search portal. County and state coverage varies.",
                  state=state, mode="discovery") | {"terms": terms[category], "place": place}


def select_sources(category, state="", county="", source_id=""):
    if category not in CATEGORIES:
        raise ValueError("category must be one of: " + ", ".join(CATEGORIES))
    if source_id:
        if source_id == "local-directory":
            return [local_source(category, state, county)]
        found = [s for s in SOURCES if s["id"] == source_id]
        if not found:
            raise ValueError("Unknown source. Use public_record_sources to see source IDs.")
        if found[0]["category"] != category:
            raise ValueError("That source belongs to category " + found[0]["category"] + ".")
        if state and found[0]["state"] and found[0]["state"] != state:
            raise ValueError("That source does not belong to the requested state.")
        return found
    if category == "court":
        ids = ["courtlistener", "recap", "courts-" + state.lower()] if state else ["courtlistener", "recap", "govinfo-courts", "justia", "pacer"]
        chosen = [s for s in SOURCES if s["id"] in ids]
    else:
        chosen = [s for s in SOURCES if s["category"] == category]
    if state or county or category in ("business", "property", "campaign"):
        chosen.append(local_source(category, state, county))
    return chosen
