const POLL_MS = 5000;
let signedOutNotice = null;

function showLocalTimes(root) {
  for (const el of root.querySelectorAll("time")) {
    const when = new Date(el.dateTime);
    if (!Number.isNaN(when.getTime())) {
      el.textContent = when.toLocaleString();
    }
  }
}

function showSignedOut() {
  if (signedOutNotice) {
    return;
  }
  const link = document.createElement("a");
  link.href = "/login";
  link.target = "_blank";
  link.rel = "noopener";
  link.textContent = "Sign in again in a new tab";
  signedOutNotice = document.createElement("p");
  signedOutNotice.className = "error";
  signedOutNotice.setAttribute("role", "alert");
  signedOutNotice.append("You are signed out. ", link, ", then carry on here.");
  const main = document.querySelector("main");
  const form = main.querySelector("form.post");
  if (form) {
    form.before(signedOutNotice);
  } else {
    main.prepend(signedOutNotice);
  }
}

function showSignedIn() {
  if (signedOutNotice) {
    signedOutNotice.remove();
    signedOutNotice = null;
  }
}

async function fetchPart(url) {
  try {
    const response = await fetch(url, { credentials: "same-origin" });
    if (response.status === 401) {
      showSignedOut();
      return null;
    }
    if (!response.ok) {
      return null;
    }
    showSignedIn();
    return await response.text();
  } catch {
    return null;
  }
}

async function refresh(el) {
  if (document.hidden) {
    return;
  }
  const appending = "after" in el.dataset;
  const url = appending
    ? `${el.dataset.poll}?after=${el.dataset.after}`
    : el.dataset.poll;
  const html = await fetchPart(url);
  if (html === null) {
    return;
  }
  const fresh = document.createElement("div");
  fresh.innerHTML = html;
  showLocalTimes(fresh);
  if (appending) {
    if (fresh.lastElementChild) {
      el.dataset.after = fresh.lastElementChild.dataset.id;
      el.append(...fresh.childNodes);
    }
  } else if (fresh.innerHTML.trim() !== el.innerHTML.trim()) {
    el.replaceChildren(...fresh.childNodes);
  }
}

function pollLater(el) {
  setTimeout(async () => {
    try {
      await refresh(el);
    } finally {
      pollLater(el);
    }
  }, POLL_MS);
}

window.addEventListener("pageshow", () => {
  for (const form of document.querySelectorAll("form.post")) {
    delete form.dataset.sent;
  }
});

document.addEventListener("DOMContentLoaded", () => {
  showLocalTimes(document);
  for (const el of document.querySelectorAll("[data-poll]")) {
    pollLater(el);
  }
  const toBottom = document.querySelector(".to-bottom");
  const bottom = document.getElementById("bottom");
  if (toBottom && bottom) {
    const watcher = new IntersectionObserver(([entry]) => {
      toBottom.hidden = entry.isIntersecting;
    });
    watcher.observe(bottom);
  }
  for (const form of document.querySelectorAll("form.post")) {
    form.addEventListener("submit", (event) => {
      if (signedOutNotice) {
        event.preventDefault();
        signedOutNotice.scrollIntoView({ block: "center" });
      } else if (form.dataset.sent) {
        event.preventDefault();
      } else {
        form.dataset.sent = "yes";
      }
    });
  }
});
