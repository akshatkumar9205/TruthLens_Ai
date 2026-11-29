const form = document.getElementById("claim-form");
const input = document.getElementById("claim-input");
const button = document.getElementById("send-btn");
const chat = document.getElementById("chat");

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
  badge.className = "badge " + data.verdict.toLowerCase().replace(/ /g, "-");
  badge.textContent = data.verdict;

  const conf = document.createElement("p");
  conf.textContent = "Confidence: " + data.confidence;

  const expl = document.createElement("p");
  expl.textContent = data.explanation;

  bubble.append(badge, conf);
  if (data.sources_conflict) {
    const warn = document.createElement("p");
    warn.textContent = "⚠️ Reliable sources disagree on this claim.";
    bubble.append(warn);
  }
  bubble.append(expl);

  if (data.sources.length) {
    const list = document.createElement("ul");
    data.sources.forEach((s) => {
      const li = document.createElement("li");
      const a = document.createElement("a");
      a.href = s.url;
      a.textContent = (s.kind === "fact-check" ? "✅ " : "") + (s.title || s.url);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.appendChild(a);
      list.appendChild(li);
    });
    bubble.append(list);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const claim = input.value.trim();
  if (!claim) return;
  addBubble("user").textContent = claim;
  input.value = "";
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