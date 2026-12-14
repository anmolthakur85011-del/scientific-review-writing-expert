import asyncio
import re
from urllib.parse import quote_plus
import httpx
from .config import settings

HEADERS = {"User-Agent": "HumanizedReviewWritingExpert/0.2 (academic literature discovery)"}


def clean_doi(value):
    if not value:
        return ""
    value = str(value).strip()
    value = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", value, flags=re.I)
    return value.strip().rstrip(".,; ")


def _year(value):
    match = re.search(r"(19|20)\d{2}", str(value or ""))
    return int(match.group(0)) if match else None


def _first(value):
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return str(value or "")


async def crossref_search(client, query, limit):
    params = {"query.bibliographic": query, "rows": min(limit, 100)}
    if settings.crossref_mailto:
        params["mailto"] = settings.crossref_mailto
    r = await client.get("https://api.crossref.org/works", params=params, headers=HEADERS, timeout=35)
    r.raise_for_status()
    out = []
    for x in r.json().get("message", {}).get("items", []):
        title = _first(x.get("title"))
        if not title:
            continue
        issued = x.get("issued", {}).get("date-parts", [[None]])[0]
        out.append({"title": title, "doi": clean_doi(x.get("DOI")),
                    "journal": _first(x.get("container-title")), "publisher": x.get("publisher", ""),
                    "year": issued[0] if issued and issued[0] else None,
                    "abstract": re.sub(r"<[^>]+>", " ", x.get("abstract", "")),
                    "source": "Crossref", "url": x.get("URL") or ("https://doi.org/" + clean_doi(x.get("DOI")) if x.get("DOI") else "")})
    return out


PUBLISHER_PREFIXES = {
    "Taylor & Francis": ["10.1080"],
    "Wiley": ["10.1002"],
    "SAGE": ["10.1177"],
    "Oxford University Press": ["10.1093"],
    "Cambridge University Press": ["10.1017"],
    "American Chemical Society": ["10.1021"],
    "Royal Society of Chemistry": ["10.1039"],
    "IEEE": ["10.1109"],
    "BMJ": ["10.1136"],
}

async def crossref_publisher_search(client, query, limit, publisher, prefix):
    """Discover publisher-indexed DOI records via Crossref; does not fetch licensed full text."""
    params = {"query.bibliographic": query, "filter": f"prefix:{prefix}", "rows": min(limit, 50)}
    if settings.crossref_mailto:
        params["mailto"] = settings.crossref_mailto
    r = await client.get("https://api.crossref.org/works", params=params, headers=HEADERS, timeout=35)
    r.raise_for_status()
    out = []
    for x in r.json().get("message", {}).get("items", []):
        title = _first(x.get("title"))
        if not title:
            continue
        issued = x.get("issued", {}).get("date-parts", [[None]])[0]
        doi = clean_doi(x.get("DOI"))
        out.append({"title": title, "doi": doi, "journal": _first(x.get("container-title")),
                    "publisher": publisher, "year": issued[0] if issued and issued[0] else None,
                    "abstract": re.sub(r"<[^>]+>", " ", x.get("abstract", "")),
                    "source": publisher, "url": "https://doi.org/" + doi if doi else x.get("URL", "")})
    return out


async def openalex_search(client, query, limit):
    params = {"search": query, "per-page": min(limit, 100)}
    if settings.openalex_api_key:
        params["api_key"] = settings.openalex_api_key
    r = await client.get("https://api.openalex.org/works", params=params, headers=HEADERS, timeout=35)
    r.raise_for_status()
    out = []
    for x in r.json().get("results", []):
        loc = x.get("primary_location") or {}
        src = loc.get("source") or {}
        doi = clean_doi(x.get("doi") or "")
        out.append({"title": x.get("title") or "", "doi": doi,
                    "journal": src.get("display_name") or "", "publisher": src.get("host_organization_name") or "",
                    "year": x.get("publication_year"), "abstract": "", "source": "OpenAlex",
                    "url": x.get("doi") or x.get("id") or ""})
    return [x for x in out if x["title"]]


async def pubmed_search(client, query, limit):
    s = await client.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        params={"db": "pubmed", "term": query, "retmax": min(limit, 100), "retmode": "json"}, headers=HEADERS, timeout=35)
    s.raise_for_status()
    ids = s.json().get("esearchresult", {}).get("idlist", [])
    if not ids:
        return []
    f = await client.get("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        params={"db": "pubmed", "id": ",".join(ids), "retmode": "json"}, headers=HEADERS, timeout=35)
    f.raise_for_status()
    data = f.json().get("result", {})
    out = []
    for pid in ids:
        x = data.get(pid, {})
        if not x:
            continue
        doi = next((a.get("value", "") for a in x.get("articleids", []) if a.get("idtype") == "doi"), "")
        out.append({"title": x.get("title", ""), "doi": clean_doi(doi), "journal": x.get("fulljournalname", ""),
                    "publisher": "", "year": _year(x.get("pubdate")), "abstract": "", "source": "PubMed",
                    "url": f"https://pubmed.ncbi.nlm.nih.gov/{pid}/"})
    return out


async def elsevier_search(client, query, limit, database="scopus"):
    """Scopus and ScienceDirect metadata search through Elsevier's authorized APIs."""
    if not settings.elsevier_api_key:
        return []
    endpoint = "scopus" if database == "scopus" else "sciencedirect"
    params = {"query": f'TITLE-ABS-KEY("{query}")' if database == "scopus" else f'"{query}"',
              "count": min(limit, 25), "start": 0, "httpAccept": "application/json"}
    headers = {**HEADERS, "X-ELS-APIKey": settings.elsevier_api_key, "Accept": "application/json"}
    if settings.elsevier_insttoken:
        headers["X-ELS-Insttoken"] = settings.elsevier_insttoken
    url = f"https://api.elsevier.com/content/search/{endpoint}"
    r = await client.get(url, params=params, headers=headers, timeout=40)
    r.raise_for_status()
    entries = r.json().get("search-results", {}).get("entry", [])
    out = []
    for x in entries:
        title = x.get("dc:title") or ""
        if not title:
            continue
        doi = clean_doi(x.get("prism:doi"))
        links = x.get("link") or []
        link = next((a.get("@href", "") for a in links if a.get("@rel") in {"scopus", "scidir", "self"}), "")
        out.append({"title": title, "doi": doi, "journal": x.get("prism:publicationName", ""),
                    "publisher": "Elsevier", "year": _year(x.get("prism:coverDate")), "abstract": x.get("dc:description", ""),
                    "source": "Scopus" if database == "scopus" else "ScienceDirect", "url": link or ("https://doi.org/" + doi if doi else "")})
    return out


async def springer_nature_search(client, query, limit):
    """Springer Nature metadata API. Nature journals are included in its coverage where indexed."""
    if not settings.springer_nature_api_key:
        return []
    params = {"api_key": settings.springer_nature_api_key, "q": f'keyword:"{query}"', "p": min(limit, 50)}
    r = await client.get("https://api.springernature.com/metadata/v1/articles", params=params, headers=HEADERS, timeout=40)
    r.raise_for_status()
    out = []
    for x in r.json().get("records", []):
        title = _first(x.get("title"))
        if not title:
            continue
        doi = clean_doi(x.get("doi"))
        out.append({"title": title, "doi": doi, "journal": x.get("publicationName", ""),
                    "publisher": x.get("publisher", "Springer Nature"), "year": _year(x.get("publicationDate")),
                    "abstract": x.get("abstract", ""), "source": "Springer Nature", "url": _first(x.get("url")) or ("https://doi.org/" + doi if doi else "")})
    return out


async def collect_literature(query, limit):
    """Aggregate open indexes and configured publisher APIs concurrently.

    Publisher-specific Crossref DOI-prefix searches broaden discovery for Taylor & Francis,
    Wiley, SAGE, OUP, CUP, ACS, RSC, IEEE and BMJ. They return metadata, not paywalled PDFs.
    """
    async with httpx.AsyncClient() as client:
        jobs = [
            ("Crossref", crossref_search(client, query, limit)),
            ("OpenAlex", openalex_search(client, query, limit)),
            ("PubMed", pubmed_search(client, query, limit)),
        ]
        for publisher, prefixes in PUBLISHER_PREFIXES.items():
            for prefix in prefixes:
                jobs.append((publisher, crossref_publisher_search(client, query, limit, publisher, prefix)))
        if settings.elsevier_api_key:
            jobs.extend([
                ("Scopus", elsevier_search(client, query, limit, "scopus")),
                ("ScienceDirect", elsevier_search(client, query, limit, "sciencedirect")),
            ])
        if settings.springer_nature_api_key:
            jobs.append(("Springer Nature", springer_nature_search(client, query, limit)))
        results = await asyncio.gather(*(job for _, job in jobs), return_exceptions=True)

    merged, seen, errors, source_counts = [], set(), [], {}
    for (source_name, _), source_result in zip(jobs, results):
        if isinstance(source_result, Exception):
            errors.append({"source": source_name, "error": str(source_result)[:300]})
            continue
        source_counts[source_name] = source_counts.get(source_name, 0) + len(source_result)
        for paper in source_result:
            key = paper["doi"].lower() or re.sub(r"\W+", "", paper["title"].lower())
            if key and key not in seen:
                seen.add(key)
                merged.append(paper)
    return merged[:limit * max(3, len(jobs))], errors, source_counts


PUBLISHER_SEARCH_URLS = {
    "Taylor & Francis": "https://www.tandfonline.com/action/doSearch?AllField={query}",
    "Wiley": "https://onlinelibrary.wiley.com/action/doSearch?AllField={query}",
    "SAGE": "https://journals.sagepub.com/action/doSearch?AllField={query}",
    "Oxford University Press": "https://academic.oup.com/search-results?page=1&q={query}",
    "Cambridge University Press": "https://www.cambridge.org/core/search?q={query}",
    "American Chemical Society": "https://pubs.acs.org/action/doSearch?AllField={query}",
    "Royal Society of Chemistry": "https://pubs.rsc.org/en/results?searchtext={query}",
    "IEEE Xplore": "https://ieeexplore.ieee.org/search/searchresult.jsp?queryText={query}",
    "BMJ": "https://www.bmj.com/search/advanced/{query}",
    "Springer Nature": "https://link.springer.com/search?query={query}",
    "Elsevier / ScienceDirect": "https://www.sciencedirect.com/search?qs={query}",
}

def publisher_search_links(query):
    from urllib.parse import quote_plus
    return [{"publisher": name, "url": template.format(query=quote_plus(query))}
            for name, template in PUBLISHER_SEARCH_URLS.items()]

