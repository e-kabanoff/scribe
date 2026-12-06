"use strict";

const byId = (id) => document.getElementById(id);
const statuses = {
  uploading: "Загрузка файла", waiting_url: "Загрузка в очереди", downloading: "Загрузка по ссылке",
  upload_failed: "Ошибка загрузки", ready: "Готово к транскрибации", queued: "В очереди",
  running: "Обработка записи", stopping: "Остановка транскрибации", stopped: "Транскрибация остановлена",
  done: "Стенограмма готова", failed: "Ошибка транскрибации",
  deleting: "Удаление записи",
};
const dateFormat = new Intl.DateTimeFormat("ru-RU", {dateStyle: "medium", timeStyle: "medium"});
const dateLabel = (value) => value ? dateFormat.format(new Date(value)) : "—";
const recordsPath = "api/records";
const recordPath = (id) => recordsPath + "/" + id;
const selectedId = () => /^[a-f0-9]{32}$/.test(location.hash.slice(1)) ? location.hash.slice(1) : null;
const passwordFlags = {upper: "заглавная буква", lower: "строчная буква", digit: "цифра", symbol: "специальный знак"};
let settings;
let sessionUser;
let passwordPolicy;
let registerMode = false;
let userToDelete;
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
  const requester = sessionUser;
  const options = {method};
  if (method !== "GET") options.headers = {"X-Scribe-Request": "1"};
  if (data !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(url, options);
  if (response.ok) return response.json();
  const payload = await response.json().catch(() => null);
  if (response.status === 401 && requester && sessionUser === requester && url !== "api/session") {
    showSession(null);
    notice("Войдите снова.");
  }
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

function policyText() {
  if (!passwordPolicy) return "";
  const {min_length, max_length} = passwordPolicy;
  const flags = Object.keys(passwordFlags).filter((key) => passwordPolicy[key]).map((key) => passwordFlags[key]);
  return `Длина от ${min_length} до ${max_length} символов` + (flags.length ? ". В пароле нужны " + flags.join(", ") + "." : ".");
}

function authMode(register) {
  registerMode = register;
  for (const [id, active] of [["login-tab", !register], ["register-tab", register]]) {
    const tab = byId(id);
    tab.classList.toggle("selected", active);
    tab.setAttribute("aria-pressed", String(active));
  }
  byId("auth-password").autocomplete = register ? "new-password" : "current-password";
  byId("auth-submit").textContent = register ? "Зарегистрироваться" : "Войти";
  byId("registration-policy").hidden = !register;
  byId("registration-policy").textContent = policyText();
}

function showSession(user, policy) {
  sessionUser = user;
  applyTheme(user?.theme || "light");
  if (policy) passwordPolicy = policy;
  settings = undefined;
  byId("auth-form").reset();
  byId("password-form").reset();
  byId("history").replaceChildren();
  byId("users").replaceChildren();
  authMode(false);
  navigate();
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  byId("theme-toggle").checked = theme === "dark";
  document.querySelector('meta[name="theme-color"]').content = theme === "dark" ? "#000000" : "#ffffff";
}

function useSettings(data) {
  settings = data;
  byId("file").accept = data.extensions.map((ext) => "." + ext).join(",");
  byId("formats").textContent = data.extensions.join(", ").toUpperCase() + " · до " + sizeLabel(data.max_bytes);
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
  const requester = sessionUser;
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
    if (sessionUser !== requester) return;
    if (xhr.status === 201) location.hash = xhr.response.id;
    else {
      if (xhr.status === 401) showSession(null);
      notice(requestError(xhr.status, xhr.response));
    }
  });
  xhr.addEventListener("error", () => {
    uploadState(false);
    if (sessionUser === requester) notice("Связь с сервером прервалась.");
  });
  xhr.send(file);
}

function showHistory(records) {
  const history = byId("history");
  const signature = JSON.stringify([selectedId(), sessionUser?.is_admin,
    records.map(({id, name, owner, status, created_at}) => [id, name, owner, status, created_at])]);
  if (history.dataset.signature === signature && history.childElementCount) return;
  history.dataset.signature = signature;
  if (!records.length) {
    if (!history.querySelector(".history-empty")) history.replaceChildren(node("p", "history-empty", "Пока нет записей"));
    return;
  }
  const groups = new Map();
  const items = [];
  for (const record of records) {
    const row = node("div", "history-row");
    const button = node("button", "history-item");
    button.type = "button";
    button.addEventListener("click", () => { location.hash = record.id; });
    const isCurrent = record.id === selectedId();
    button.classList.toggle("active", isCurrent);
    if (isCurrent) button.setAttribute("aria-current", "page");
    button.append(node("span", "history-name", record.name),
      node("span", "history-meta", dateLabel(record.created_at)),
      node("span", "history-meta", statuses[record.status]));
    const edit = node("button", "history-edit", "✎");
    edit.type = "button";
    edit.disabled = ["waiting_url", "downloading", "deleting"].includes(record.status);
    edit.setAttribute("aria-label", "Переименовать запись " + record.name);
    edit.addEventListener("click", () => {
      const dialog = byId("rename-dialog");
      dialog.dataset.id = record.id;
      byId("rename-title").value = record.name;
      dialog.showModal();
      byId("rename-title").select();
    });
    row.append(button, edit);
    if (sessionUser?.is_admin) {
      if (!groups.has(record.owner)) {
        const group = node("section", "history-group");
        group.append(node("h3", "", record.owner));
        groups.set(record.owner, group);
        items.push(group);
      }
      groups.get(record.owner).append(row);
    } else {
      items.push(row);
    }
  }
  history.replaceChildren(...items);
}

function showRecord(record) {
  const {status} = record;
  current = record;
  byId("record-title").textContent = record.name;
  byId("record-date").textContent = sessionUser?.is_admin
    ? dateLabel(record.created_at) + " · " + record.owner : dateLabel(record.created_at);
  byId("status-name").textContent = statuses[status];
  const uploading = ["uploading", "waiting_url", "downloading"].includes(status);
  const busy = ["uploading", "downloading", "running", "stopping"].includes(status) ||
    ["running", "stopping"].includes(record.chat_status);
  const cancellable = ["queued", "running"].includes(status);
  byId("status-detail").textContent = record.error ||
    (uploading && record.size ? "Получено " + sizeLabel(record.size) : status === "ready" ?
      "Файл сохранён. Запустите распознавание, когда будете готовы." :
      status === "done" ? "Длительность " + timeLabel(record.duration) : "");
  const start = byId("start");
  start.hidden = !["ready", "failed", "stopped"].includes(status);
  start.textContent = status === "ready" ? "Запустить транскрибацию" : "Повторить транскрибацию";
  byId("stop").hidden = !cancellable;
  byId("delete-record").disabled = busy;
  byId("record-progress").hidden = !(uploading || ["queued", "running"].includes(status));
  setProgress("record", record.phase || statuses[status], record.percent);
  byId("run-times").hidden = !(record.started_at || record.finished_at);
  byId("started").textContent = dateLabel(record.started_at);
  byId("finished").textContent = dateLabel(record.finished_at);
  byId("chat-info").textContent = record.chat_status === "stopping" ? "Останавливаем ответ…" : record.chat_error ||
    (record.chat_status === "running" ? "Служба готовит ответ. Первый запрос может занять больше времени." :
      record.chat_status === "queued" ? "Вопрос в очереди." : "");
  updateChatControl(record.chat_status);
}

function updateChatControl(status) {
  const send = byId("send");
  send.textContent = status ? "■ Стоп" : "Отправить";
  send.disabled = status === "stopping";
  byId("prompt").readOnly = Boolean(status);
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
      byId("transcript").closest("details").open = true;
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
    const header = node("div", "message-heading");
    const details = node("div");
    details.append(node("b", "", message.role === "user" ? "Вы" : "Ответ по записи"),
      node("span", "muted", message.created_at ? dateLabel(message.created_at) : "Время неизвестно"));
    const remove = node("button", "history-edit", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", "Удалить сообщение");
    const id = current.id;
    remove.addEventListener("click", () => act(remove,
      () => api(recordPath(id) + "/chat/" + message.id, "DELETE"), showRecord));
    header.append(details, remove);
    entry.append(header);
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
    if (!settings) {
      const data = await api("api/settings");
      if (version !== generation) return;
      useSettings(data);
    }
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

function fillPolicyForm() {
  byId("min-length").value = passwordPolicy.min_length;
  byId("max-length").value = passwordPolicy.max_length;
  for (const name of Object.keys(passwordFlags)) byId("policy-" + name).checked = passwordPolicy[name];
  byId("policy-result").textContent = "";
}

function showUsers(users) {
  const container = byId("users");
  const existing = new Map([...container.children].map((row) => [row.dataset.id, row]));
  const rows = users.map((user) => {
    const key = String(user.id);
    const signature = JSON.stringify(user);
    let row = existing.get(key);
    if (row?.dataset.signature === signature) return row;
    row = node("div", "user-row");
    row.dataset.id = key;
    row.dataset.signature = signature;
    const summary = node("div");
    const state = user.is_admin ? "Администратор" : user.deleting ? "Удаляется" :
      user.blocked ? "Заблокирован" : "Активен";
    summary.append(node("strong", "", user.username), node("p", "muted", state + " · Записей " + user.records));
    row.append(summary);
    if (!user.is_admin && !user.deleting) {
      const actions = node("div", "user-buttons");
      const block = node("button", "secondary", user.blocked ? "Разблокировать" : "Заблокировать");
      block.addEventListener("click", () => {
        const action = user.blocked ? "unblock" : "block";
        act(block, () => api(`api/admin/users/${user.id}/${action}`, "POST"), loadUsers);
      });
      const remove = node("button", "danger", "Удалить");
      remove.addEventListener("click", () => {
        userToDelete = user;
        const dialog = byId("delete-user-dialog");
        dialog.returnValue = "";
        byId("delete-user-text").textContent =
          `Учётная запись «${user.username}», её записи, стенограммы и переписка будут удалены.`;
        dialog.showModal();
      });
      actions.append(block, remove);
      row.append(actions);
    }
    return row;
  });
  if (rows.length !== container.children.length || rows.some((row, i) => row !== container.children[i])) {
    container.replaceChildren(...rows);
  }
}

async function loadUsers() {
  const version = generation;
  try {
    const [users, records] = await Promise.all([api("api/admin/users"), api(recordsPath)]);
    if (version === generation) {
      showUsers(users);
      showHistory(records);
    }
  } catch (error) {
    if (version === generation) notice(error.message);
  }
}

async function refreshAdmin(version) {
  await loadUsers();
  if (version === generation) pollTimer = setTimeout(() => refreshAdmin(version), 1800);
}

function navigate() {
  clearTimeout(pollTimer);
  generation += 1;
  const id = selectedId();
  notice();
  if (mediaElement) {
    mediaElement.removeAttribute("src");
    mediaElement.load();
  }
  current = result = mediaElement = activeLine = null;
  activeChatRevision = -1;
  byId("player").replaceChildren();
  byId("transcript").replaceChildren();
  byId("topics").replaceChildren();
  byId("speaker-filter").replaceChildren(new Option("Все участники", ""));
  lineElements.clear();
  byId("messages").replaceChildren();
  byId("prompt").value = "";
  byId("record-title").textContent = "Открытие записи…";
  byId("record-date").textContent = "";
  byId("status-name").textContent = "";
  byId("status-detail").textContent = "";
  byId("record-progress").hidden = byId("run-times").hidden = byId("start").hidden = true;
  byId("stop").hidden = true;
  byId("delete-record").disabled = true;
  byId("result-view").hidden = true;
  const ready = Boolean(sessionUser && !sessionUser.must_change);
  const adminPage = ready && sessionUser.is_admin && location.hash === "#admin";
  const passwordPage = Boolean(sessionUser && (sessionUser.must_change || location.hash === "#password"));
  const library = ready && !adminPage && !passwordPage;
  byId("auth-view").hidden = Boolean(sessionUser);
  byId("password-view").hidden = !passwordPage;
  byId("password-intro").hidden = !sessionUser?.must_change;
  byId("password-logout").hidden = !sessionUser?.must_change;
  byId("admin-view").hidden = !adminPage;
  byId("sidebar").hidden = !ready;
  byId("open-admin").hidden = !sessionUser?.is_admin;
  byId("account-name").textContent = sessionUser?.username || "";
  document.body.classList.toggle("account-layout", !ready);
  byId("upload-view").hidden = !library || Boolean(id);
  byId("record-view").hidden = !library || !id;
  if (passwordPage) byId("change-policy").textContent = policyText();
  if (adminPage) {
    fillPolicyForm();
    refreshAdmin(generation);
  }
  if (library) refresh(generation);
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
    button.disabled = false;
  }
}

byId("file-tab").addEventListener("click", () => selectMode(false));
byId("url-tab").addEventListener("click", () => selectMode(true));
byId("choose").addEventListener("click", () => byId("file").click());
byId("login-tab").addEventListener("click", () => { notice(); authMode(false); });
byId("register-tab").addEventListener("click", () => { notice(); authMode(true); });
byId("auth-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const endpoint = registerMode ? "api/register" : "api/session";
  act(byId("auth-submit"), () => api(endpoint, "POST", {
    username: byId("username").value.trim(),
    password: byId("auth-password").value,
  }), ({user, policy}) => showSession(user, policy));
});
byId("password-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const password = byId("next-password").value;
  if (password !== byId("repeat-password").value) {
    notice("Новые пароли не совпадают.");
    return;
  }
  act(byId("password-submit"), () => api("api/password", "POST", {
    current_password: byId("current-password").value,
    password,
  }), ({user, policy}) => {
    if (location.hash === "#password") history.replaceState(null, "", location.pathname);
    showSession(user, policy);
  });
});
for (const id of ["logout", "password-logout"]) {
  byId(id).addEventListener("click", () => act(byId(id), () => api("api/session", "DELETE"), () => {
    history.replaceState(null, "", location.pathname);
    showSession(null);
  }));
}
byId("open-admin").addEventListener("click", () => { location.hash = "admin"; });
byId("account-name").addEventListener("click", () => {
  byId("profile-name").textContent = sessionUser.username;
  byId("profile-dialog").showModal();
});
byId("open-password").addEventListener("click", () => {
  byId("profile-dialog").close();
  location.hash = "password";
});
byId("sidebar-toggle").addEventListener("click", () => {
  const collapsed = document.body.classList.toggle("sidebar-collapsed");
  byId("sidebar-content").hidden = collapsed;
  byId("sidebar-toggle").setAttribute("aria-expanded", String(!collapsed));
  byId("sidebar-toggle").setAttribute("aria-label", collapsed ? "Развернуть меню" : "Свернуть меню");
});

const resizeHistory = byId("history-resize");
function setHistoryHeight(value) {
  const height = Math.round(Math.max(90, Math.min(900, value)));
  byId("history").style.height = height + "px";
  resizeHistory.setAttribute("aria-valuenow", String(height));
}
let historyDrag;
resizeHistory.addEventListener("pointerdown", (event) => {
  if (event.button !== 0 || !event.isPrimary) return;
  historyDrag = {y: event.clientY, height: byId("history").getBoundingClientRect().height};
  resizeHistory.setPointerCapture(event.pointerId);
});
resizeHistory.addEventListener("pointermove", (event) => {
  if (historyDrag && event.isPrimary) setHistoryHeight(historyDrag.height + event.clientY - historyDrag.y);
});
resizeHistory.addEventListener("lostpointercapture", () => { historyDrag = null; });
resizeHistory.addEventListener("keydown", (event) => {
  const height = byId("history").getBoundingClientRect().height;
  const values = {ArrowUp: height - 20, ArrowDown: height + 20, Home: 90, End: 900};
  if (!(event.key in values)) return;
  event.preventDefault();
  setHistoryHeight(values[event.key]);
});

function confirmLibraryClear(all) {
  const dialog = byId("clear-records-dialog");
  dialog.dataset.scope = all ? "all" : "own";
  byId("clear-description").textContent = all
    ? "Записи всех пользователей, их исходные файлы, стенограммы и переписка будут удалены."
    : "Все ваши записи, их исходные файлы, стенограммы и переписка будут удалены.";
  byId("clear-error").textContent = "";
  dialog.showModal();
}
byId("clear-library").addEventListener("click", () => confirmLibraryClear(true));
byId("clear-own-records").addEventListener("click", () => confirmLibraryClear(false));
byId("clear-cancel").addEventListener("click", () => byId("clear-records-dialog").close());
byId("clear-confirm").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const dialog = byId("clear-records-dialog");
  const all = dialog.dataset.scope === "all";
  const version = generation;
  button.disabled = true;
  byId("clear-cancel").disabled = true;
  byId("clear-error").textContent = "";
  try {
    const data = await api(all ? "api/admin/records" : "api/profile/records", "DELETE");
    dialog.close();
    if (byId("profile-dialog").open) byId("profile-dialog").close();
    if (version === generation) {
      if (all) await loadUsers();
      else if (selectedId()) {
        history.replaceState(null, "", location.pathname);
        navigate();
      } else if (location.hash === "#admin") await loadUsers();
      else navigate();
      notice("Удалено записей: " + data.deleted);
    }
  } catch (error) {
    byId("clear-error").textContent = error.message;
  } finally {
    button.disabled = false;
    byId("clear-cancel").disabled = false;
  }
});
byId("clear-records-dialog").addEventListener("cancel", (event) => {
  if (byId("clear-confirm").disabled) event.preventDefault();
});
byId("policy-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const policy = {min_length: byId("min-length").valueAsNumber, max_length: byId("max-length").valueAsNumber};
  for (const name of Object.keys(passwordFlags)) policy[name] = byId("policy-" + name).checked;
  act(byId("policy-submit"), () => api("api/admin/policy", "POST", policy), (updated) => {
    passwordPolicy = updated;
    byId("policy-result").textContent = "Требования сохранены.";
  });
});
byId("delete-user-dialog").addEventListener("close", async (event) => {
  const user = userToDelete;
  userToDelete = null;
  if (!user || event.currentTarget.returnValue !== "delete") return;
  const version = generation;
  try {
    await api("api/admin/users/" + user.id, "DELETE");
    if (version === generation) loadUsers();
  } catch (error) {
    if (version === generation) notice(error.message);
  }
});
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
byId("stop").addEventListener("click", (event) => {
  const id = selectedId();
  act(event.currentTarget, () => api(recordPath(id) + "/stop", "POST"), showRecord);
});
byId("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!current || byId("send").disabled) return;
  if (current.chat_status) {
    act(byId("send"), () => api(recordPath(current.id) + "/chat/stop", "POST"), showRecord);
    return;
  }
  const prompt = byId("prompt").value.trim();
  if (!prompt) return;
  const version = generation;
  updateChatControl("queued");
  await act(byId("send"), () => api(recordPath(current.id) + "/chat", "POST", {prompt}), (record) => {
    byId("prompt").value = "";
    showRecord(record);
  });
  if (version === generation) updateChatControl(current.chat_status);
});
byId("theme-toggle").addEventListener("change", async (event) => {
  const toggle = event.currentTarget;
  const user = sessionUser;
  const theme = toggle.checked ? "dark" : "light";
  toggle.disabled = true;
  try {
    await api("api/profile/theme", "POST", {theme});
    if (sessionUser === user) user.theme = theme;
  } catch (error) {
    notice(error.message);
  } finally {
    applyTheme(sessionUser?.theme || "light");
    toggle.disabled = false;
  }
});
byId("rename-cancel").addEventListener("click", () => byId("rename-dialog").close());
byId("rename-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const dialog = byId("rename-dialog");
  const name = byId("rename-title").value.trim();
  if (!name) return;
  act(byId("rename-submit"), () => api(recordPath(dialog.dataset.id) + "/rename", "POST", {name}), (record) => {
    if (record.id === selectedId()) showRecord(record);
    dialog.close();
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
    const {user, policy, version} = await api("api/session");
    if (version) {
      byId("sidebar-version").textContent = "Версия " + version;
      byId("app-version").textContent = "Версия " + version;
      byId("app-version").hidden = false;
    }
    showSession(user, policy);
  } catch (error) {
    notice(error.message);
  }
}

initialize();
