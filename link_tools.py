import ipaddress                                      # to recognise private/internal IP addresses
import re                                             # to tidy up words from URL slugs
import socket                                         # to look up which IP a website name points to
from urllib.parse import urlparse, urljoin, unquote   # unquote turns %20 etc. back into normal text
import requests                                       # to download the page
from bs4 import BeautifulSoup                         # to read the page's HTML

MAX_BYTES = 1_000_000                                 # never download more than about 1 MB
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TruthLensBot/1.0; educational project)"}  # tell sites who we are


def looks_like_url(text):
    t = text.strip()                                  # remove spaces around the text
    return t.lower().startswith(("http://", "https://")) and " " not in t and "\n" not in t  # one single web link


def _is_public_host(hostname):
    try:
        infos = socket.getaddrinfo(hostname, None)    # find the IP address(es) for this website name
    except socket.gaierror:
        return False                                  # the name doesn't exist
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])         # turn the text into an IP object
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False                              # internal addresses are blocked
    return True


def _check_url(url):
    p = urlparse(url)                                 # split the link into parts
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("Please paste a full link starting with http:// or https://")
    if p.port not in (None, 80, 443):
        raise ValueError("That kind of link isn't supported.")
    if not _is_public_host(p.hostname):
        raise ValueError("That link can't be opened by this tool.")


def _title_from_slug(url):
    """Guess a headline from hyphenated words in the URL path when page text is missing."""
    path = unquote(urlparse(url).path)                # path after the domain
    parts = [p for p in path.split("/") if p]         # non-empty path segments
    candidates = [p for p in parts if p.count("-") >= 3]  # slug segments usually have several hyphens
    if not candidates:
        return ""
    slug = max(candidates, key=len)                   # pick the longest slug segment
    slug = re.sub(r"\.(html?|php|cms|ece)$", "", slug, flags=re.I)  # strip common article extensions
    words = [w for w in slug.split("-") if w]
    words = [w for w in words if not (w.isdigit() and len(w) >= 5)]  # drop long numeric IDs
    return " ".join(words)


def _download(url):
    for _ in range(4):                                # follow at most 3 redirects
        _check_url(url)                               # check every address, including redirect targets
        resp = requests.get(url, headers=HEADERS, timeout=8,
                            allow_redirects=False, stream=True)  # we follow redirects ourselves, safely
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")   # where the site wants to send us
            resp.close()
            if not location:
                raise ValueError("That link redirects somewhere I can't follow.")
            url = urljoin(url, location)              # build the full next address
            continue
        resp.raise_for_status()                       # turn 404, 403 etc. into errors
        if "html" not in resp.headers.get("Content-Type", "").lower():
            resp.close()
            raise ValueError("That link isn't a normal web page (it may be a PDF, image or video).")
        raw = b""
        for chunk in resp.iter_content(65536):        # read in small pieces
            raw += chunk
            if len(raw) > MAX_BYTES:                  # stop if the page is huge
                break
        resp.close()
        return raw
    raise ValueError("That link redirects too many times.")


def get_page_text(url):
    """Return {'title': ..., 'text': ...} for a news page, or raise ValueError with a friendly message."""
    try:
        raw = _download(url.strip())
    except ValueError:
        raise                                         # our own friendly messages pass through
    except requests.HTTPError as e:                   # the site answered with an error code
        code = e.response.status_code if e.response is not None else 0
        if code in (401, 402, 403, 429, 451):         # blocked, paywalled or rate-limited
            raise ValueError("This site blocks automated readers, so I can't open it. Please paste the headline instead.")
        raise ValueError("I couldn't open that link (the site returned an error). Try pasting the headline instead.")
    except requests.RequestException:                 # network problems, timeouts
        raise ValueError("I couldn't open that link. The site may be down or too slow. Try pasting the headline instead.")
    soup = BeautifulSoup(raw, "html.parser")          # read the HTML
    title = ""
    og = soup.find("meta", property="og:title")       # the headline sites give to social media
    if og and og.get("content"):
        title = og["content"].strip()
    elif soup.title and soup.title.string:
        title = soup.title.string.strip()             # fall back to the browser tab title
    desc = ""
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", property="og:description")
    if meta and meta.get("content"):
        desc = meta["content"].strip()                # the short summary under the headline
    paragraphs = []
    for p in soup.find_all("p"):                      # collect the first real paragraphs
        t = p.get_text(" ", strip=True)
        if len(t) > 60:                               # skip menus and tiny fragments
            paragraphs.append(t)
        if sum(len(x) for x in paragraphs) > 500:     # only the opening paragraph(s)
            break
    parts = [x for x in (title, desc, " ".join(paragraphs)) if x]
    text = ". ".join(parts)[:900]                    # headline first, so the search uses it
    if len(text) < 80:                                # JS-rendered or thin page returned almost no text
        slug_title = _title_from_slug(url)            # try reading words from the URL path
        if len(slug_title.split()) >= 5:              # only use if it has at least 5 words
            return {
                "title": slug_title + " (taken from the link)",
                "text": slug_title,
            }
    return {"title": title or url, "text": text}