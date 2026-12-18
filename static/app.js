"use strict";

// موجة صوت زخرفية بأعمدة متفاوتة، بعضها كهرماني
(function buildWave() {
  const wave = document.getElementById("wave");
  const heights = [18, 30, 44, 26, 52, 38, 20, 46, 54, 32, 22, 48, 40, 28, 50, 34, 18, 42, 54, 30, 24, 46, 36, 20, 50, 44, 26, 38, 52, 22, 34, 48, 28, 16, 40, 54, 32, 24, 44, 36];
  heights.forEach((h, i) => {
    const bar = document.createElement("i");
    bar.style.height = h + "px";
    bar.style.animationDelay = (i * 45) + "ms";
    if (i % 7 === 3) bar.className = "hot";
    wave.appendChild(bar);
  });
})();

const form = document.getElementById("extract-form");
const urlInput = document.getElementById("url");
const submitBtn = document.getElementById("submit-btn");
const progress = document.getElementById("progress");
const progressText = document.getElementById("progress-text");
const errorBox = document.getElementById("error");
const result = document.getElementById("result");
const qualityField = document.getElementById("quality-field");

// WAV بلا ضغط، فالجودة لا تعنيه
form.addEventListener("change", () => {
  const format = form.querySelector('input[name="format"]:checked').value;
  qualityField.disabled = format === "wav";
});

document.getElementById("paste-btn").addEventListener("click", async () => {
  try {
    urlInput.value = (await navigator.clipboard.readText()).trim();
    urlInput.focus();
  } catch {
    urlInput.focus();
    showError("المتصفح منع قراءة الحافظة. الصق الرابط بنفسك في الخانة.");
  }
});

function showError(message) {
  errorBox.textContent = message;
  errorBox.hidden = false;
}

function formatDuration(seconds) {
  if (!seconds && seconds !== 0) return "";
  const s = Math.round(seconds);
  const m = Math.floor(s / 60);
  return m + ":" + String(s % 60).padStart(2, "0");
}

function formatSize(bytes) {
  if (!bytes) return "";
  if (bytes < 1024 * 1024) return Math.round(bytes / 1024) + " KB";
  return (bytes / (1024 * 1024)).toFixed(1) + " MB";
}

const STAGES = [
  "نفحص الرابط…",
  "نجلب بيانات الفيديو من المنصة…",
  "نحمّل المسار الصوتي…",
  "نحوّل الصوت بالصيغة اللي اخترتها…",
  "قريب يكمل، الفيديوهات الطويلة تأخذ وقتها…",
];

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  errorBox.hidden = true;
  result.hidden = true;

  const url = urlInput.value.trim();
  if (!url) {
    showError("الصق رابط الفيديو أولا.");
    urlInput.focus();
    return;
  }
  const startRaw = document.getElementById("start").value;
  const endRaw = document.getElementById("end").value;
  const payload = {
    url,
    format: form.querySelector('input[name="format"]:checked').value,
    quality: Number(form.querySelector('input[name="quality"]:checked').value),
    start: startRaw === "" ? null : Number(startRaw),
    end: endRaw === "" ? null : Number(endRaw),
  };
  if (payload.start !== null && payload.end !== null && payload.end <= payload.start) {
    showError("وقت النهاية لازم يكون بعد وقت البداية.");
    return;
  }

  submitBtn.disabled = true;
  document.body.classList.add("working");
  progress.hidden = false;
  let stage = 0;
  progressText.textContent = STAGES[0];
  const timer = setInterval(() => {
    stage = Math.min(stage + 1, STAGES.length - 1);
    progressText.textContent = STAGES[stage];
  }, 4000);

  try {
    const response = await fetch("/api/extract", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(data.error || "صرات مشكلة غير متوقعة. جرّب مرة أخرى.");
    }

    document.getElementById("result-name").textContent = data.title || "الصوت المستخرج";
    const sub = [data.uploader, formatDuration(data.duration),
                 (data.format || "").toUpperCase(), formatSize(data.size_bytes)]
      .filter(Boolean).join(" · ");
    document.getElementById("result-sub").textContent = sub;
    const thumb = document.getElementById("result-thumb");
    if (data.thumbnail) {
      thumb.src = data.thumbnail;
      thumb.hidden = false;
    } else {
      thumb.hidden = true;
      thumb.removeAttribute("src");
    }
    const audio = document.getElementById("result-audio");
    audio.src = data.preview_url;
    document.getElementById("result-download").href = data.download_url;
    result.hidden = false;
    result.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (err) {
    showError(err.message || "تعذّر الاتصال بالسيرفر. تأكد من الإنترنت وجرّب مرة أخرى.");
  } finally {
    clearInterval(timer);
    progress.hidden = true;
    submitBtn.disabled = false;
    document.body.classList.remove("working");
  }
});
