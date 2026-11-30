const form = document.getElementById("claim-form");
const input = document.getElementById("claim-input");
const button = document.getElementById("send-btn");
const chat = document.getElementById("chat");

const imageInput = document.getElementById("image-input");
const ocrBtn = document.getElementById("ocr-btn");
const ocrStatus = document.getElementById("ocr-status");

const analyzerView = document.getElementById("analyzer-view");
const openNewsBtn = document.getElementById("open-news-btn");
const newsBtnLabel = document.getElementById("news-btn-label");
const newsSection = document.getElementById("country-news");
const countrySelect = document.getElementById("country-select");
const newsGrid = document.getElementById("news-grid");
const newsStatus = document.getElementById("news-status");
const showMoreBtn = document.getElementById("show-more-news");
const initialNewsEl = document.getElementById("initial-news-data");

const PAGE_SIZE = 4;
const AUTO_REFRESH_MS = 5 * 60 * 1000; // 5 minutes
const COUNTRY_STORAGE_KEY = "truthlens_selected_country";
const SUPPORTED_COUNTRIES = new Set(["IN", "US", "GB", "CA", "AU", "DE", "JP"]);

let allArticles = [];
let visibleCount = 0;
let refreshTimerId = null;

function addBubble(who) {
  const div = document.createElement("div");
  div.className = "bubble " + who;
  chat.appendChild(div);
  div.scrollIntoView({ behavior: "smooth" });
  return div;
}

function renderResult(bubble, data) {
  bubble.textContent = "";
  const badge = document.createElement("span");
  badge.className = "badge " + String(data.verdict || "UNVERIFIED").toLowerCase().replace(/ /g, "-");
  badge.textContent = data.verdict || "UNVERIFIED";

  const conf = document.createElement("p");
  conf.textContent = "Confidence: " + (data.confidence || "LOW");

  const expl = document.createElement("p");
  expl.textContent = data.explanation || "";

  bubble.append(badge, conf);
  if (data.sources_conflict) {
    const warn = document.createElement("p");
    warn.textContent = "⚠️ Reliable sources disagree on this claim.";
    bubble.append(warn);
  }
  bubble.append(expl);

  if (Array.isArray(data.sources) && data.sources.length) {
    const list = document.createElement("ul");
    data.sources.forEach((s) => {
      if (!s || !/^https?:\/\//.test(s.url || "")) return;
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = s.url;
      a.textContent = (s.kind === "fact-check" ? "✅ " : "") + (s.title || s.url);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.appendChild(a);
      list.appendChild(li);
    });
    if (list.children.length) bubble.append(list);
  }
}

if (ocrBtn && imageInput && input) {
  ocrBtn.addEventListener("click", async () => {
    const file = imageInput.files && imageInput.files[0];
    if (!file) {
      if (ocrStatus) ocrStatus.textContent = "Please choose an image file first.";
      return;
    }

    const formData = new FormData();
    formData.append("image", file);

    ocrBtn.disabled = true;
    if (button) button.disabled = true;
    if (ocrStatus) ocrStatus.textContent = "Extracting text from image…";

    try {
      const response = await fetch("/api/ocr", {
        method: "POST",
        body: formData,
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (ocrStatus) {
          ocrStatus.textContent = "⚠️ " + (data.error || "Could not read text from the image.");
        }
        return;
      }

      input.value = (data.text || "").slice(0, 2000);
      if (ocrStatus) {
        ocrStatus.textContent = "Text loaded into the input box. Check it and submit.";
      }
      input.focus();
    } catch (err) {
      if (ocrStatus) {
        ocrStatus.textContent = "⚠️ Could not reach the server. Please try again.";
      }
    } finally {
      ocrBtn.disabled = false;
      if (button) button.disabled = false;
    }
  });
}

if (form && input && button && chat) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const claim = input.value.trim();
    if (!claim) return;
    addBubble("user").textContent = claim;
    input.value = "";
    if (imageInput) imageInput.value = "";
    if (ocrStatus) ocrStatus.textContent = "";
    button.disabled = true;
    const botBubble = addBubble("bot");
    botBubble.textContent = "Searching Google and analysing sources… ⏳";
    try {
      const response = await fetch("/api/check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ claim }),
      });
      const data = await response.json();
      if (!response.ok) {
        botBubble.textContent = "⚠️ " + (data.error || "Something went wrong.");
      } else {
        renderResult(botBubble, data);
      }
    } catch (err) {
      botBubble.textContent = "⚠️ Could not reach the server. Please try again in a minute.";
    } finally {
      button.disabled = false;
    }
  });
}

function formatPublishedTime(rawDateStr) {
  if (!rawDateStr) return "";
  const parsed = new Date(rawDateStr);
  if (Number.isNaN(parsed.getTime())) return rawDateStr;

  try {
    return (
      parsed.toLocaleString("en-IN", {
        timeZone: "Asia/Kolkata",
        day: "2-digit",
        month: "short",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        hour12: true,
      }) + " IST"
    );
  } catch (_) {
    return rawDateStr;
  }
}

function guessClientCountry() {
  try {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    if (tz === "Asia/Kolkata" || tz === "Asia/Calcutta") return "IN";
    if (tz.startsWith("America/")) return "US";
  } catch (_) {
    // Ignore timezone detection errors
  }

  const lang = (navigator.language || "").toUpperCase();
  if (lang.endsWith("-IN") || lang === "HI") return "IN";
  if (lang.endsWith("-US")) return "US";
  return null;
}

function getInitialCountry() {
  const params = new URLSearchParams(window.location.search);
  const queryCountry = (params.get("country") || "").trim().toUpperCase();
  if (SUPPORTED_COUNTRIES.has(queryCountry)) {
    return queryCountry;
  }

  try {
    const saved = (localStorage.getItem(COUNTRY_STORAGE_KEY) || "").trim().toUpperCase();
    if (SUPPORTED_COUNTRIES.has(saved)) {
      return saved;
    }
  } catch (_) {
    // Ignore storage errors
  }

  const guessed = guessClientCountry();
  if (guessed && SUPPORTED_COUNTRIES.has(guessed)) {
    return guessed;
  }

  const currentVal = (countrySelect && countrySelect.value ? countrySelect.value : "IN").toUpperCase();
  return SUPPORTED_COUNTRIES.has(currentVal) ? currentVal : "IN";
}

function createFallbackThumb(sourceText) {
  const box = document.createElement("div");
  box.className = "news-thumb-fallback";
  box.textContent = (sourceText || "NEWS").slice(0, 12).toUpperCase();
  return box;
}

function renderHeadlineCard(item) {
  const article = document.createElement("article");
  article.className = "news-item";

  const srcText = item.source || "News Feed";
  if (item.image && /^https?:\/\//.test(item.image)) {
    const img = document.createElement("img");
    img.className = "news-thumb";
    img.src = item.image;
    img.alt = item.title || srcText;
    img.loading = "lazy";
    img.addEventListener("error", () => {
      img.replaceWith(createFallbackThumb(srcText));
    }, { once: true });
    article.append(img);
  } else {
    article.append(createFallbackThumb(srcText));
  }

  const a = document.createElement("a");
  a.href = /^https?:\/\//.test(item.link || "") ? item.link : "#";
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = item.title || "Untitled";

  const meta = document.createElement("div");
  meta.className = "news-meta";

  const src = document.createElement("span");
  src.textContent = srcText;

  const pub = document.createElement("span");
  pub.textContent = formatPublishedTime(item.published);

  meta.append(src, pub);
  article.append(a, meta);
  return article;
}

function updateNewsStatus(country) {
  if (!newsStatus) return;
  if (!allArticles.length) {
    newsStatus.textContent = "No headlines available for " + country + ".";
    return;
  }
  newsStatus.textContent =
    "Showing " + Math.min(visibleCount, allArticles.length) +
    " of " + allArticles.length + " stories for " + country;
}

function renderBatchUpTo(count, country) {
  if (!newsGrid) return;
  const target = Math.min(Math.max(PAGE_SIZE, count), allArticles.length);
  const nextSlice = allArticles.slice(visibleCount, target);
  nextSlice.forEach((item) => newsGrid.appendChild(renderHeadlineCard(item)));
  visibleCount += nextSlice.length;

  updateNewsStatus(country);
  if (showMoreBtn) {
    showMoreBtn.hidden = visibleCount >= allArticles.length;
  }
}

function renderNextBatch(country) {
  renderBatchUpTo(visibleCount + PAGE_SIZE, country);
}

function setArticles(articles, country, keepCount) {
  allArticles = Array.isArray(articles) ? articles : [];
  visibleCount = 0;
  if (newsGrid) newsGrid.replaceChildren();
  if (showMoreBtn) showMoreBtn.hidden = true;
  renderBatchUpTo(keepCount || PAGE_SIZE, country);
}

async function loadCountryNews(code, options) {
  const opts = options || {};
  const silent = Boolean(opts.silent);
  const keepCount = opts.keepCount || PAGE_SIZE;
  if (!countrySelect || !newsGrid || !newsStatus) return;

  const requested = (code || countrySelect.value || "IN").toUpperCase();
  const country = SUPPORTED_COUNTRIES.has(requested) ? requested : "IN";
  countrySelect.value = country;

  if (!silent) {
    countrySelect.disabled = true;
    allArticles = [];
    visibleCount = 0;
    newsGrid.replaceChildren();
    if (showMoreBtn) showMoreBtn.hidden = true;
    newsStatus.textContent = "Loading stories for " + country + "...";
  }

  try {
    const response = await fetch("/api/news?country=" + encodeURIComponent(country));
    const data = await response.json();
    if (!response.ok) {
      if (!silent) {
        newsStatus.textContent = "⚠️ " + (data.error || "Could not load headlines.");
      }
      return;
    }

    const freshArticles = Array.isArray(data.articles) ? data.articles : [];
    if (silent && !freshArticles.length) return;

    setArticles(freshArticles, country, silent ? keepCount : PAGE_SIZE);
  } catch (err) {
    if (!silent) {
      newsStatus.textContent = "⚠️ Could not reach the server for news.";
    }
  } finally {
    if (!silent) {
      countrySelect.disabled = false;
    }
  }
}

function startAutoRefresh() {
  stopAutoRefresh();
  refreshTimerId = setInterval(() => {
    const isNewsOpen = newsSection && newsSection.classList.contains("open");
    if (
      isNewsOpen &&
      !document.hidden &&
      countrySelect &&
      !countrySelect.disabled
    ) {
      loadCountryNews(countrySelect.value, { silent: true, keepCount: visibleCount });
    }
  }, AUTO_REFRESH_MS);
}

function stopAutoRefresh() {
  if (refreshTimerId !== null) {
    clearInterval(refreshTimerId);
    refreshTimerId = null;
  }
}

function setNewsView(isNewsOpen) {
  if (!newsSection || !openNewsBtn) return;
  newsSection.classList.toggle("open", isNewsOpen);
  if (analyzerView) analyzerView.classList.toggle("hidden", isNewsOpen);
  openNewsBtn.setAttribute("aria-expanded", String(isNewsOpen));
  if (newsBtnLabel) newsBtnLabel.textContent = isNewsOpen ? "Analyzer" : "News";

  if (isNewsOpen) {
    if (allArticles.length === 0) {
      loadCountryNews(countrySelect ? countrySelect.value : getInitialCountry());
    }
    startAutoRefresh();
  } else {
    stopAutoRefresh();
  }
}

if (countrySelect) {
  const initialCountry = getInitialCountry();
  const serverCountry = (countrySelect.value || "IN").toUpperCase();
  countrySelect.value = initialCountry;

  if (initialNewsEl && initialCountry === serverCountry) {
    try {
      const parsedInitial = JSON.parse(initialNewsEl.textContent || "[]");
      if (Array.isArray(parsedInitial) && parsedInitial.length > 0) {
        setArticles(parsedInitial, initialCountry, PAGE_SIZE);
      }
    } catch (_) {
      // Ignore malformed initial JSON
    }
  } else if (initialCountry !== serverCountry) {
    loadCountryNews(initialCountry);
  }
}

if (openNewsBtn) {
  openNewsBtn.addEventListener("click", () => {
    const currentlyOpen = newsSection && newsSection.classList.contains("open");
    setNewsView(!currentlyOpen);
  });
}

if (countrySelect) {
  countrySelect.addEventListener("change", (event) => {
    const chosen = (event.target.value || "IN").toUpperCase();
    try {
      localStorage.setItem(COUNTRY_STORAGE_KEY, chosen);
    } catch (_) {
      // Ignore storage errors
    }
    loadCountryNews(chosen);
  });
}

if (showMoreBtn) {
  showMoreBtn.addEventListener("click", () => {
    const country = countrySelect ? countrySelect.value : "IN";
    renderNextBatch(country);
  });
}