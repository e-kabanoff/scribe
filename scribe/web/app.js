"use strict";

const byId = (id) => document.getElementById(id);
const statuses = {
  uploading: "Загрузка файла", waiting_url: "Загрузка в очереди", downloading: "Загрузка по ссылке",
  upload_failed: "Ошибка загрузки", ready: "Готово к транскрибации", queued: "В очереди",
  running: "Обработка записи", done: "Стенограмма готова", failed: "Ошибка транскрибации",
  deleting: "Удаление записи",
};
const dateFormat = new Intl.DateTimeFormat("ru-RU", {dateStyle: "medium", timeStyle: "medium"});
const dateLabel = (value) => value ? dateFormat.format(new Date(value)) : "—";
const recordsPath = "api/records";
const recordPath = (id) => recordsPath + "/" + id;
const selectedId = () => /^[a-f0-9]{32}$/.test(location.hash.slice(1)) ? location.hash.slice(1) : null;
let settings;
let uploadInProgress = false;
let current;
let result;
let mediaElement;
let activeLine = null;
let activeChatRevision = -1;
let pollTimer;
let generation = 0;
const lineElements = new Map();

function node(tag, className, value) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (value !== undefined) element.textContent = value;
  return element;
}

async function api(url, method = "GET", data) {
  const options = {method};
  if (method !== "GET") options.headers = {"X-Scribe-Request": "1"};
  if (data !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(url, options);
  if (response.ok) return response.json();
  const payload = await response.json().catch(() => null);
  throw new Error(requestError(response.status, payload));
}

function requestError(status, payload) {
  if (payload?.error) return payload.error;
  if (status === 413) return "Файл превышает допустимый размер.";
  if ([502, 503, 504].includes(status)) return "Служба временно недоступна.";
  return "Запрос не выполнен.";
}

function notice(message = "") {
  byId("notice").textContent = message;
  byId("notice").hidden = !message;
}

function setProgress(prefix, label, percent) {
  const indicator = byId(prefix + "-meter");
  byId(prefix === "upload" ? "upload-label" : "record-phase").textContent = label;
  byId(prefix + "-percent").textContent = percent == null ? "" : percent + "%";
  if (percent == null) indicator.removeAttribute("value");
  else indicator.value = percent;
}

function sizeLabel(bytes) {
  const mib = bytes / 1024 ** 2;
  return mib >= 1024 ? (mib / 1024).toLocaleString("ru-RU", {maximumFractionDigits: 2}) + " ГБ"
    : mib.toLocaleString("ru-RU", {maximumFractionDigits: 1}) + " МБ";
}

function selectMode(urlMode) {
  byId("file-tab").classList.toggle("selected", !urlMode);
  byId("url-tab").classList.toggle("selected", urlMode);
  byId("file-tab").setAttribute("aria-pressed", String(!urlMode));
  byId("url-tab").setAttribute("aria-pressed", String(urlMode));
  byId("file-panel").hidden = urlMode;
  byId("url-panel").hidden = !urlMode;
}

function uploadState(active) {
  uploadInProgress = active;
  byId("choose").disabled = active;
  byId("file").disabled = active;
  byId("url-panel").querySelector("button").disabled = active;
  byId("upload-progress").hidden = !active;
}

function uploadFile(file) {
  if (!file || !settings || uploadInProgress) return;
  notice();
  const suffix = file.name.split(".").pop().toLowerCase();
  if (!file.name.includes(".") || !settings.extensions.includes(suffix)) {
    notice("Расширение файла отсутствует или запрещено.");
    return;
  }
  if (!file.size || file.size > settings.max_bytes) {
    notice("Файл пуст или превышает допустимый размер.");
    return;
  }
  uploadState(true);
  setProgress("upload", "Загрузка файла", 0);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", recordsPath + "/upload");
  xhr.responseType = "json";
  xhr.setRequestHeader("X-Scribe-Request", "1");
  xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
  xhr.upload.addEventListener("progress", (event) => {
    const percent = event.lengthComputable ? Math.min(99, Math.floor(event.loaded * 100 / event.total)) : null;
    setProgress("upload", "Загрузка файла", percent);
  });
  xhr.upload.addEventListener("load", () => setProgress("upload", "Сохранение файла", 99));
  xhr.addEventListener("load", () => {
    uploadState(false);
    if (xhr.status === 201) location.hash = xhr.response.id;
    else notice(requestError(xhr.status, xhr.response));
  });
  xhr.addEventListener("error", () => {
    uploadState(false);
    notice("Связь с сервером прервалась.");
  });
  xhr.send(file);
}

function showHistory(records) {
  const history = byId("history");
  if (!records.length) {
    if (!history.querySelector(".history-empty")) history.replaceChildren(node("p", "history-empty", "Пока нет записей"));
    return;
  }
  const existing = new Map([...history.querySelectorAll("button")].map((item) => [item.dataset.id, item]));
  const items = records.map((record) => {
    let button = existing.get(record.id);
    if (!button) {
      button = node("button", "history-item");
      button.type = "button";
      button.dataset.id = record.id;
      button.addEventListener("click", () => { location.hash = record.id; });
      button.append(node("span", "history-name"), node("span", "history-meta"));
    }
    const isCurrent = record.id === selectedId();
    button.classList.toggle("active", isCurrent);
    if (isCurrent) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
    button.firstChild.textContent = record.name;
    button.lastChild.textContent = statuses[record.status];
    return button;
  });
  if (items.length !== history.children.length || items.some((item, index) => history.children[index] !== item)) {
    history.replaceChildren(...items);
  }
}

function showRecord(record) {
  const {status} = record;
  current = record;
  byId("record-title").textContent = record.name;
  byId("record-date").textContent = dateLabel(record.created_at);
  byId("status-name").textContent = statuses[status];
  const uploading = ["uploading", "waiting_url", "downloading"].includes(status);
  const busy = ["uploading", "downloading", "running"].includes(status) || record.chat_status === "running";
  byId("status-detail").textContent = record.error ||
    (uploading && record.size ? "Получено " + sizeLabel(record.size) : status === "ready" ?
      "Файл сохранён. Запустите распознавание, когда будете готовы." :
      status === "done" ? "Длительность " + timeLabel(record.duration) : "");
  const start = byId("start");
  start.hidden = !["ready", "failed"].includes(status);
  start.textContent = status === "failed" ? "Повторить транскрибацию" : "Запустить транскрибацию";
  byId("delete-record").disabled = busy;
  byId("record-progress").hidden = !(uploading || ["queued", "running"].includes(status));
  setProgress("record", record.phase || statuses[status], record.percent);
  byId("run-times").hidden = !record.started_at;
  byId("started").textContent = dateLabel(record.started_at);
  byId("finished").textContent = dateLabel(record.finished_at);
  byId("chat-info").textContent = record.chat_error ||
    (record.chat_status === "running" ? "Служба готовит ответ. Первый запрос может занять больше времени." :
      record.chat_status === "queued" ? "Вопрос в очереди." : "");
  byId("send").disabled = Boolean(record.chat_status);
}

function timeLabel(value) {
  if (!Number.isFinite(value)) return "—";
  const seconds = Math.max(0, Math.floor(value));
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((part) => String(part).padStart(2, "0")).join(":");
}

function seek(seconds) {
  if (!mediaElement) return;
  mediaElement.currentTime = seconds;
  highlight();
}

function timeButton(seconds, onClick) {
  const button = node("button", "time-link", timeLabel(seconds));
  button.type = "button";
  button.setAttribute("aria-label", "Перейти к " + timeLabel(seconds));
  button.addEventListener("click", () => { seek(seconds); if (onClick) onClick(); });
  return button;
}

function speakerLabel(speaker) {
  return speaker ? "Участник " + speaker : "Голос не определён";
}

function showLines() {
  if (!result) return;
  const value = byId("speaker-filter").value;
  const box = byId("transcript");
  const list = document.createDocumentFragment();
  lineElements.clear();
  result.utterances.forEach((line, index) => {
    if (value && value !== String(line.speaker)) return;
    const article = node("article", "line");
    const heading = node("div", "line-head");
    heading.append(timeButton(line.start), node("span", "speaker", speakerLabel(line.speaker)));
    article.append(heading, node("p", "", line.text));
    lineElements.set(index, article);
    list.append(article);
  });
  if (!list.childNodes.length) list.append(node("p", "muted", "Речь в записи не обнаружена."));
  box.replaceChildren(list);
  activeLine = null;
  highlight();
}

function highlight() {
  if (!result || !mediaElement) return;
  const lines = result.utterances;
  const time = mediaElement.currentTime;
  let low = 0;
  let high = lines.length;
  while (low < high) {
    const middle = Math.floor((low + high) / 2);
    if (lines[middle].start <= time + 0.02) low = middle + 1;
    else high = middle;
  }
  const index = low - 1;
  const line = index >= 0 && time <= lines[index].end + 0.02 ? lineElements.get(index) : null;
  if (line === activeLine) return;
  activeLine?.classList.remove("active");
  line?.classList.add("active");
  activeLine = line;
}

function showResult(record, payload) {
  result = payload;
  mediaElement = node(record.media.endsWith(".mp4") ? "video" : "audio");
  mediaElement.controls = true;
  mediaElement.preload = "metadata";
  mediaElement.src = recordPath(record.id) + "/media";
  mediaElement.addEventListener("timeupdate", highlight);
  byId("player").replaceChildren(mediaElement);
  const topics = byId("topics");
  const topicButtons = payload.topics.map((topic) => {
    const button = node("button", "topic");
    button.type = "button";
    button.append(node("span", "time-link", timeLabel(topic.start)), node("span", "", topic.title));
    button.addEventListener("click", () => {
      if (byId("speaker-filter").value) {
        byId("speaker-filter").value = "";
        showLines();
      }
      seek(topic.start);
      lineElements.get(topic.first)?.scrollIntoView({block: "nearest"});
    });
    return button;
  });
  topics.replaceChildren(...(topicButtons.length ? topicButtons : [node("p", "muted", "Темы отсутствуют.")]));
  const filter = byId("speaker-filter");
  filter.replaceChildren(new Option("Все участники", ""));
  for (const speaker of new Set(payload.utterances.map((line) => line.speaker))) {
    filter.add(new Option(speakerLabel(speaker), String(speaker)));
  }
  showLines();
  byId("chat").hidden = !settings.chat_enabled;
  byId("result-view").hidden = false;
}

function showMessages(messages) {
  const box = byId("messages");
  const items = messages.map((message) => {
    const entry = node("article", "message " + message.role);
    entry.append(node("b", "", message.role === "user" ? "Вы" : "Ответ по записи"));
    for (const part of message.text.split(/(\[\d{2}:\d{2}:\d{2}\])/)) {
      if (message.role === "assistant" && /^\[\d{2}:\d{2}:\d{2}\]$/.test(part)) {
        const [h, m, s] = part.slice(1, -1).split(":").map(Number);
        const time = h * 3600 + m * 60 + s;
        if (time <= current.duration) {
          entry.append(timeButton(time));
          continue;
        }
      }
      entry.append(document.createTextNode(part));
    }
    return entry;
  });
  box.replaceChildren(...items);
  box.scrollTop = box.scrollHeight;
}

async function refresh(version) {
  const id = selectedId();
  try {
    const records = await api(recordsPath);
    if (version !== generation) return;
    showHistory(records);
    if (!id) return;
    const record = records.find((item) => item.id === id);
    if (!record) {
      history.replaceState(null, "", location.pathname);
      navigate();
      notice("Запись не найдена.");
      return;
    }
    showRecord(record);
    if (record.status === "done" && !result) {
      const payload = await api(recordPath(id) + "/result");
      if (version !== generation) return;
      showResult(record, payload);
    }
    if (record.status === "done" && settings?.chat_enabled && record.revision !== activeChatRevision) {
      const messages = await api(recordPath(id) + "/chat");
      if (version !== generation) return;
      showMessages(messages);
      activeChatRevision = record.revision;
    }
  } catch (error) {
    if (version === generation) notice(error.message);
  } finally {
    if (version === generation) pollTimer = setTimeout(() => refresh(version), 1400);
  }
}

function navigate() {
  clearTimeout(pollTimer);
  generation += 1;
  const id = selectedId();
  notice();
  current = result = mediaElement = activeLine = null;
  activeChatRevision = -1;
  byId("player").replaceChildren();
  byId("messages").replaceChildren();
  byId("prompt").value = "";
  byId("record-title").textContent = "Открытие записи…";
  byId("record-date").textContent = "";
  byId("status-name").textContent = "";
  byId("status-detail").textContent = "";
  byId("record-progress").hidden = byId("run-times").hidden = byId("start").hidden = true;
  byId("delete-record").disabled = true;
  byId("result-view").hidden = true;
  byId("upload-view").hidden = Boolean(id);
  byId("record-view").hidden = !id;
  refresh(generation);
}

async function act(button, action, callback) {
  button.disabled = true;
  notice();
  const version = generation;
  try {
    const value = await action();
    if (version === generation) callback(value);
  } catch (error) {
    if (version === generation) notice(error.message);
  } finally {
    if (version === generation) button.disabled = false;
  }
}

byId("file-tab").addEventListener("click", () => selectMode(false));
byId("url-tab").addEventListener("click", () => selectMode(true));
byId("choose").addEventListener("click", () => byId("file").click());
byId("file").addEventListener("change", (event) => {
  uploadFile(event.target.files[0]);
  event.target.value = "";
});
const drop = byId("drop");
drop.addEventListener("dragover", (event) => { event.preventDefault(); drop.classList.add("dragging"); });
drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
drop.addEventListener("drop", (event) => {
  event.preventDefault();
  drop.classList.remove("dragging");
  if (event.dataTransfer.files.length > 1) notice("Выберите один файл.");
  else uploadFile(event.dataTransfer.files[0]);
});
byId("url-panel").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (uploadInProgress) return;
  notice();
  uploadState(true);
  setProgress("upload", "Добавление записи в очередь", null);
  try {
    const record = await api(recordsPath + "/url", "POST", {url: byId("url").value.trim()});
    byId("url").value = "";
    location.hash = record.id;
  } catch (error) {
    notice(error.message);
  } finally {
    uploadState(false);
  }
});
byId("new-record").addEventListener("click", () => { location.hash = ""; });
byId("speaker-filter").addEventListener("change", showLines);
byId("start").addEventListener("click", (event) => {
  const id = selectedId();
  act(event.currentTarget, () => api(recordPath(id) + "/start", "POST"), showRecord);
});
byId("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!current || current.chat_status || byId("send").disabled) return;
  const prompt = byId("prompt").value.trim();
  if (!prompt) return;
  act(byId("send"), () => api(recordPath(current.id) + "/chat", "POST", {prompt}), (record) => {
    byId("prompt").value = "";
    showRecord(record);
  });
});
byId("delete-record").addEventListener("click", () => byId("delete-dialog").showModal());
byId("delete-dialog").addEventListener("close", (event) => {
  const id = selectedId();
  if (event.currentTarget.returnValue === "delete" && id) {
    act(byId("delete-record"), () => api(recordPath(id), "DELETE"), () => { location.hash = ""; });
  }
});
window.addEventListener("hashchange", navigate);

async function initialize() {
  try {
    settings = await api("api/settings");
    byId("file").accept = settings.extensions.map((ext) => "." + ext).join(",");
    byId("formats").textContent = settings.extensions.join(", ").toUpperCase() + " · до " + sizeLabel(settings.max_bytes);
    navigate();
  } catch (error) {
    notice(error.message);
  }
}

initialize();
