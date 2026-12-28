const ROLES = { TA: "채용", HRM: "인사운영", HRD: "교육", BP: "HRBP", OD: "조직문화", PAY: "급여", CB: "평가보상", ER: "노무", HRC: "HR 컨설팅" };
const GRADES = { member: "실무자", mid: "준리더", lead: "리더" };
const TYPES = { enterprise: "대기업", consulting: "컨설팅과 외국계", smb: "스타트업과 중소" };
const DAY = 86400000;
const KST = 9 * 3600000;
const WEEKDAYS = "일월화수목금토";
const wide = matchMedia("(min-width: 1100px)");

const $ = (id) => document.getElementById(id);
const read = (key, fallback) => {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    return fallback;
  }
};
const write = (key, value) => localStorage.setItem(key, JSON.stringify(value));

const state = {
  jobs: [],
  sources: [],
  meta: {},
  view: "list",
  failed: false,
  roles: new Set(),
  grade: "all",
  exp: "",
  group: "all",
  sort: "latest",
  query: "",
  review: false,
  older: false,
  since: 0,
  firstVisit: false,
  pass: { ids: [], at: 0 },
  saved: new Set(read("hrRadarBookmarks", [])),
  savedInfo: read("hrRadarSavedInfo", {}),
  opened: new Set(read("hrRadarReadJobs", [])),
  passed: new Set(read("hrRadarPassed", [])),
  interest: new Set(read("hrRadarInterestGroups", ["SK", "카카오", "딜로이트"])),
};

async function load() {
  state.view = "list";
  $("viewList").hidden = false;
  $("viewList").innerHTML = `<div class="wait" aria-hidden="true">${"<i></i>".repeat(12)}</div>`;
  try {
    const [jobs, coverage, meta] = await Promise.all(["jobs", "coverage", "meta"].map(fetchJson));
    state.jobs = Array.isArray(jobs) ? jobs : [];
    state.sources = Array.isArray(coverage.sources) ? coverage.sources : [];
    state.meta = meta || {};
    state.failed = false;
  } catch {
    state.failed = true;
    render();
    return;
  }
  markVisit();
  keepSavedInfo();
  setUpConditions();
  readAddress();
  render();
}

async function fetchJson(name) {
  const response = await fetch(`data/${name}.json?v=${Date.now()}`, { cache: "no-store" });
  if (!response.ok) throw new Error(`${name} ${response.status}`);
  return response.json();
}

// 같은 탭에서 새로 고쳐도 「지난 방문」이 바로 지금으로 바뀌지 않게, 탭이 열려 있는 동안은 처음 값을 쓴다
function markVisit() {
  const kept = sessionStorage.getItem("hrRadarSince") ?? localStorage.getItem("hrRadarLastVisitAt") ?? "";
  sessionStorage.setItem("hrRadarSince", kept);
  localStorage.setItem("hrRadarLastVisitAt", new Date().toISOString());
  const last = Date.parse(kept);
  state.firstVisit = Number.isNaN(last);
  state.since = state.firstVisit ? Date.now() - DAY : last;
}

/* 거르기 */

function visibleJobs() {
  const jobs = state.jobs.filter(matches);
  if (state.sort === "company") return jobs.sort((a, b) => `${a.company}${a.title}`.localeCompare(`${b.company}${b.title}`, "ko"));
  if (state.sort === "deadline") return jobs.sort((a, b) => time(a.deadline) - time(b.deadline) || time(b.first_seen) - time(a.first_seen));
  return jobs.sort((a, b) => time(b.first_seen) - time(a.first_seen));
}

function matches(job) {
  if (state.roles.size && !(job.role || []).some((role) => state.roles.has(role))) return false;
  if (state.grade !== "all" && job.grade !== state.grade) return false;
  if (state.type !== "all" && job.company_type !== state.type) return false;
  if (state.group !== "all" && job.company_group !== state.group) return false;
  if (state.review && job.hr_confidence !== "review") return false;
  if (state.query && !hasWords(searchText(job), state.query)) return false;
  return matchesExp(job);
}

// 경력을 모르는 공고는 빠뜨리지 않고 함께 보인다
function matchesExp(job) {
  if (!state.exp || !knowsExp(job)) return true;
  const [from, to] = state.exp.split("-").map(Number);
  return (job.exp_max ?? 99) >= from && (job.exp_min ?? 0) <= (to === 15 ? 99 : to);
}

// 「인사 담당」은 「인사/총무 담당자」도 찾는다
const hasWords = (text, query) => query.toLowerCase().split(/\s+/).every((word) => text.includes(word));

const knowsExp = (job) => Number.isFinite(job.exp_min) || Number.isFinite(job.exp_max);

function searchText(job) {
  return [job.title, job.company, job.company_group, job.source_label, job.location, ...(job.role || []), roleNames(job), job.description]
    .filter(Boolean).join(" ").toLowerCase();
}

const conditionCount = () => [state.grade !== "all", state.exp, state.type !== "all", state.group !== "all", state.review, state.sort !== "latest"].filter(Boolean).length;
const isFiltered = () => state.roles.size > 0 || state.query || state.grade !== "all" || state.exp || state.type !== "all" || state.group !== "all" || state.review;

// 값을 아는 공고가 다섯에 하나도 안 되는 조건은 걸러지지 않으므로 감춘다
function setUpConditions() {
  const known = state.jobs.filter(knowsExp).length;
  $("expBox").hidden = known * 5 < state.jobs.length;
  const types = Object.keys(TYPES).map((type) => [type, state.jobs.filter((job) => job.company_type === type).length]).filter(([, n]) => n);
  $("typeBox").hidden = !types.length;
  $("type").innerHTML = `<option value="all">전체</option>${types.map(([type, n]) => `<option value="${type}">${TYPES[type]} (${n}건)</option>`).join("")}`;
  const groups = [...new Set(state.jobs.map((job) => job.company_group).filter(Boolean))].sort((a, b) => a.localeCompare(b, "ko"));
  $("groupBox").hidden = groups.length < 2;
  $("group").innerHTML = `<option value="all">전체</option>${groups.map((group) => `<option>${escapeHtml(group)}</option>`).join("")}`;
  const review = state.jobs.filter((job) => job.hr_confidence === "review").length;
  $("reviewText").textContent = `직무가 분명하지 않은 공고만 (${review}건)`;
  placeConditions();
}

function placeConditions() {
  (wide.matches ? $("condSide") : $("condHome")).append($("cond"));
  if (wide.matches && $("condSheet").open) $("condSheet").close();
}

/* 주소에 지금 보는 상태를 남긴다. 되돌아가기와 즐겨찾기가 통한다 */

const choice = (id, value, basic) => ([...$(id).options].some((option) => option.value === value) ? value : basic);

function readAddress() {
  const params = new URLSearchParams(location.hash.slice(1));
  state.view = ["list", "pass", "saved"].includes(params.get("view")) ? params.get("view") : "list";
  state.roles = new Set((params.get("role") || "").split(",").filter((role) => Object.hasOwn(ROLES, role)));
  state.grade = Object.hasOwn(GRADES, params.get("grade")) ? params.get("grade") : "all";
  state.exp = $("expBox").hidden ? "" : choice("exp", params.get("exp"), "");
  state.type = $("typeBox").hidden ? "all" : choice("type", params.get("type"), "all");
  state.group = $("groupBox").hidden ? "all" : choice("group", params.get("group"), "all");
  state.sort = ["deadline", "company"].includes(params.get("sort")) ? params.get("sort") : "latest";
  state.query = params.get("q") || "";
  state.review = params.has("review");
  if (state.view === "pass") startPass();
}

function writeAddress(push = false) {
  const params = new URLSearchParams();
  if (state.view !== "list") params.set("view", state.view);
  if (state.roles.size) params.set("role", [...state.roles].join(","));
  if (state.grade !== "all") params.set("grade", state.grade);
  if (state.exp) params.set("exp", state.exp);
  if (state.type !== "all") params.set("type", state.type);
  if (state.group !== "all") params.set("group", state.group);
  if (state.sort !== "latest") params.set("sort", state.sort);
  if (state.query) params.set("q", state.query);
  if (state.review) params.set("review", "1");
  const hash = params.toString().replaceAll("%2C", ",");
  history[push ? "pushState" : "replaceState"](null, "", hash ? `#${hash}` : location.pathname + location.search);
}

/* 그리기 */

function render() {
  document.body.classList.toggle("on-saved", state.view === "saved");
  document.body.classList.toggle("on-pass", state.view === "pass");
  for (const [view, id] of Object.entries({ list: "viewList", pass: "viewPass", saved: "viewSaved" })) $(id).hidden = state.view !== view;
  document.querySelectorAll(".tabs [data-view]").forEach((tab) => {
    if (tab.dataset.view === state.view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  });
  $("checked").textContent = checkedText();
  if (state.failed) {
    $({ list: "viewList", pass: "viewPass", saved: "viewSaved" }[state.view]).innerHTML = note("공고를 불러오지 못했습니다", "인터넷 연결을 확인하고 다시 시도해 주세요.", "retry", "다시 시도");
    return;
  }
  renderControls();
  renderRoles();
  if (state.view === "list") renderList();
  if (state.view === "pass") renderPass();
  renderSaved();
  renderSources();
}

function renderControls() {
  if ($("q").value.trim() !== state.query) $("q").value = state.query;
  document.querySelector(`[name="grade"][value="${state.grade}"]`).checked = true;
  $("exp").value = state.exp;
  $("expHint").hidden = !state.exp;
  $("type").value = state.type;
  $("group").value = state.group;
  $("sort").value = state.sort;
  $("review").checked = state.review;
  const count = conditionCount();
  $("condCount").textContent = count ? `조건 ${count}` : "조건";
  $("condClear").hidden = !count;
  $("condDone").textContent = `공고 ${visibleJobs().length}건 보기`;
  const queue = passQueue().length;
  $("tabPass").textContent = queue ? `훑어보기 ${queue}` : "훑어보기";
}

function renderRoles() {
  const count = (role) => state.jobs.filter((job) => (job.role || []).includes(role)).length;
  const roles = Object.keys(ROLES).map((role) => [role, count(role)]).filter(([role, n]) => n || state.roles.has(role)).sort((a, b) => b[1] - a[1]);
  const item = (role, name, n, on) => `<li><button type="button" data-role="${role}" aria-pressed="${on}">${name} <span>${n}</span></button></li>`;
  const focused = document.activeElement?.dataset?.role;
  $("roles").innerHTML = item("", "전체", state.jobs.length, !state.roles.size) + roles.map(([role, n]) => item(role, ROLES[role], n, state.roles.has(role))).join("");
  if (!wide.matches && state.roles.size === 1) {
    const on = $("roles").querySelector('[aria-pressed="true"]');
    $("roles").scrollLeft = on.offsetLeft - ($("roles").clientWidth - on.offsetWidth) / 2;
  }
  if (focused !== undefined) $("roles").querySelector(`[data-role="${focused}"]`)?.focus();
}

function renderList() {
  const jobs = visibleJobs();
  if (!jobs.length) {
    $("viewList").innerHTML = note("조건에 맞는 공고가 없습니다", "직무나 조건을 줄이면 더 볼 수 있습니다.", "clear", "조건 모두 지우기");
    return;
  }
  const { shown, folded } = split(jobs);
  const rest = folded.reduce((sum, group) => sum + group.jobs.length, 0);
  $("viewList").innerHTML = lead(jobs.length) + shown.map(section).join("")
    + (rest ? `<button class="btn plain older" type="button" data-act="older">${state.sort === "latest" ? "지난" : "나머지"} 공고 ${rest}건 더 보기</button>` : "");
}

function lead(count) {
  if (isFiltered()) return `<div class="lead"><p role="status">조건에 맞는 공고 ${count}건</p><button class="btn plain" type="button" data-act="clear">조건 모두 지우기</button></div>`;
  const fresh = state.jobs.filter((job) => time(job.first_seen) > state.since).length;
  const when = state.firstVisit ? "지난 하루 동안" : "지난 방문 뒤";
  const text = fresh ? `${when} 새로 찾은 공고 ${fresh}건` : `${when} 새로 찾은 공고는 없습니다`;
  return `<div class="lead"><p role="status">${text}</p>${passQueue().length ? '<button class="btn plain" type="button" data-view="pass">한 건씩 훑어보기</button>' : ""}</div>`;
}

// 날짜순일 때는 두 주 넘은 공고를, 다른 순서일 때는 60건 뒤를 접어 둔다. 걸러서 40건 아래면 다 보인다
function split(jobs) {
  const groups = state.sort === "latest" ? byDay(jobs) : state.sort === "deadline" ? byDeadline(jobs) : [{ name: "회사 이름순", jobs }];
  if (state.older || jobs.length <= 40) return { shown: groups, folded: [] };
  if (state.sort === "latest") {
    const recent = groups.filter((group) => !group.old);
    return recent.length ? { shown: recent, folded: groups.filter((group) => group.old) } : { shown: groups.slice(0, 1), folded: groups.slice(1) };
  }
  const shown = [];
  const folded = [];
  let room = 60;
  for (const group of groups) {
    if (room > 0) shown.push({ ...group, jobs: group.jobs.slice(0, room), total: group.jobs.length });
    if (group.jobs.length > room) folded.push({ jobs: group.jobs.slice(Math.max(0, room)) });
    room -= group.jobs.length;
  }
  return { shown, folded };
}

function byDay(jobs) {
  const today = dayNumber(Date.now());
  const week = weekNumber(today);
  const groups = new Map();
  for (const job of jobs) {
    const day = dayNumber(time(job.first_seen));
    const weeks = week - weekNumber(day);
    let group;
    if (day >= today) group = { name: "오늘", sub: dayText(today) };
    else if (day === today - 1) group = { name: "어제", sub: dayText(day) };
    else if (weeks <= 0) group = { name: "이번 주", sub: "" };
    else if (weeks <= 2) group = { name: weeks === 1 ? "지난주" : "2주 전", sub: weekText(day) };
    else group = { name: monthText(day), sub: "", old: true };
    if (!groups.has(group.name)) groups.set(group.name, { ...group, jobs: [] });
    groups.get(group.name).jobs.push(job);
  }
  return [...groups.values()];
}

function byDeadline(jobs) {
  const dated = jobs.filter((job) => job.deadline);
  const open = jobs.filter((job) => !job.deadline);
  return [{ name: "마감일이 있는 공고", jobs: dated }, { name: "마감일이 없는 공고", jobs: open }].filter((group) => group.jobs.length);
}

function section(group) {
  return `<section class="day"><h2 class="day-h">${group.name}${group.sub ? ` <small>${group.sub}</small>` : ""} <b>${group.total ?? group.jobs.length}건</b></h2><ul>${group.jobs.map(row).join("")}</ul></section>`;
}

function row(job) {
  const saved = state.saved.has(job.id);
  const due = dueText(job.deadline);
  const facts = [
    roleNames(job),
    job.location,
    job.grade === "lead" ? GRADES.lead : "",
    expText(job),
    job.hr_confidence === "review" ? "직무 확인 필요" : "",
    state.interest.has(job.company_group) || state.interest.has(job.company) ? "관심 회사" : "",
    job.gone ? "공고가 내려갔습니다" : "",
  ].filter(Boolean).map((fact) => `<span>${escapeHtml(fact)}</span>`).join("");
  const id = escapeHtml(job.id);
  const body = `<span class="row-t"><span class="mk">${escapeHtml(job.title)}</span></span><span class="row-m"><b>${escapeHtml(job.company)}</b>${facts}</span>`;
  return `<li class="row${saved ? " is-saved" : ""}${state.opened.has(job.id) ? " is-read" : ""}" data-id="${id}">`
    + (job.gone ? `<div class="row-a">${body}</div>` : `<a class="row-a" data-open href="${escapeHtml(safeUrl(job.url))}" target="_blank" rel="noopener noreferrer">${body}</a>`)
    + `<span class="due${due.hot ? " hot" : ""}">${due.text}</span>`
    + `<button class="save" type="button" data-save aria-pressed="${saved}" aria-label="저장, ${escapeHtml(job.title)}">${ICON_SAVE}</button></li>`;
}

const ICON_SAVE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 4h11v16.5L12 16.6l-5.5 3.9z"/></svg>';

const note = (title, text, act, label) => `<div class="note"><h2>${title}</h2><p>${text}</p>${act ? `<button class="btn solid" type="button" data-act="${act}">${label}</button>` : ""}</div>`;

/* 저장한 공고 */

const infoOf = ({ title, company, url, role, location, deadline, first_seen }) => ({ title, company, url, role, location, deadline, first_seen });

// 저장한 공고의 이름을 볼 때마다 적어 두어야, 자료에서 빠진 뒤에도 무엇이 내려갔는지 보인다
function keepSavedInfo() {
  const saved = state.jobs.filter((job) => state.saved.has(job.id));
  for (const job of saved) state.savedInfo[job.id] = infoOf(job);
  if (saved.length) write("hrRadarSavedInfo", state.savedInfo);
}

function savedJobs() {
  const byId = new Map(state.jobs.map((job) => [job.id, job]));
  return [...state.saved]
    .map((id) => byId.get(id) || (state.savedInfo[id] && { ...state.savedInfo[id], id, gone: true }))
    .filter(Boolean)
    .sort((a, b) => Boolean(a.gone) - Boolean(b.gone) || time(a.deadline) - time(b.deadline) || time(b.first_seen) - time(a.first_seen));
}

function renderSaved() {
  const jobs = savedJobs();
  const count = jobs.length;
  $("tabSaved").textContent = count ? `저장 ${count}` : "저장";
  $("kept").innerHTML = `<h2>저장한 공고${count ? ` ${count}` : ""}</h2>${count ? `<ul>${jobs.map(row).join("")}</ul>` : "<p>공고 오른쪽 책갈피를 누르면 여기에 모입니다.</p>"}`;
  if (state.view !== "saved") return;
  $("viewSaved").innerHTML = count
    ? section({ name: "저장한 공고", sub: "마감이 가까운 순", jobs })
    : note("저장한 공고가 없습니다", "공고 오른쪽 책갈피를 누르면 여기에 모이고, 마감이 가까운 것부터 보입니다.", "list", "공고 보기");
}

function toggleSave(id) {
  const job = state.jobs.find((item) => item.id === id);
  const adding = !state.saved.has(id);
  if (adding) {
    state.saved.add(id);
    if (job) state.savedInfo[id] = infoOf(job);
  } else {
    state.saved.delete(id);
    delete state.savedInfo[id];
  }
  write("hrRadarBookmarks", [...state.saved]);
  write("hrRadarSavedInfo", state.savedInfo);
  document.querySelectorAll(`#viewList .row[data-id="${CSS.escape(id)}"]`).forEach((item) => {
    item.classList.toggle("is-saved", adding);
    item.classList.toggle("just-saved", adding);
    item.querySelector("[data-save]").setAttribute("aria-pressed", adding);
  });
  const box = document.activeElement?.closest("#kept, #viewSaved");
  const at = box ? [...box.querySelectorAll("[data-save]")].indexOf(document.activeElement) : -1;
  renderSaved();
  if (at < 0) return;
  const left = box.querySelectorAll("[data-save]");
  (left[Math.min(at, left.length - 1)] || $("main")).focus({ preventScroll: true });
}

function markOpened(id) {
  state.opened.add(id);
  write("hrRadarReadJobs", [...state.opened]);
  document.querySelectorAll(`.row[data-id="${CSS.escape(id)}"]`).forEach((item) => item.classList.add("is-read"));
}

/* 훑어보기: 지난 이레 동안 찾은 공고 가운데 아직 안 본 것 */

function passQueue() {
  const from = Date.now() - 7 * DAY;
  return state.jobs
    .filter((job) => time(job.first_seen) > from && !state.passed.has(job.id) && !state.opened.has(job.id) && !state.saved.has(job.id))
    .filter(matches)
    .sort((a, b) => time(b.first_seen) - time(a.first_seen));
}

const startPass = () => { state.pass = { ids: passQueue().map((job) => job.id), at: 0 }; };

function renderPass() {
  const { ids, at } = state.pass;
  const job = state.jobs.find((item) => item.id === ids[at]);
  if (!job) {
    const hours = (state.meta.schedule_kst || []).map((text) => `${Number(text.slice(0, 2))}시`).join(", ");
    $("viewPass").innerHTML = note(`${isFiltered() ? "조건에 맞는 " : ""}새 공고를 모두 봤습니다`, hours ? `공고는 하루에 ${hours}에 새로 가져옵니다.` : "", "list", "공고 목록 보기");
    return;
  }
  const facts = [
    ["회사", job.company],
    ["직무", roleNames(job)],
    ["지역", job.location],
    ["직급", job.grade === "lead" ? GRADES.lead : ""],
    ["경력", expText(job) || "원문에서 확인"],
    ["마감", dueText(job.deadline).text || (job.source === "wanted" ? "상시 채용" : "원문에서 확인")],
    ["찾은 곳", [job.source_label, ...(job.also_on || [])].filter(Boolean).join(", ")],
  ].filter(([, value]) => value);
  $("viewPass").innerHTML = `<div class="pass">
    <div class="pass-n"><span>최근 7일 <b>${ids.length}건</b> 가운데 ${at + 1}번째</span>${at ? '<button type="button" class="back" data-act="back">이전 공고</button>' : ""}<button type="button" class="back" data-act="list">목록</button></div>
    <progress max="${ids.length}" value="${at + 1}" aria-label="훑어본 만큼"></progress>
    <div class="pass-b"><h2>${escapeHtml(job.title)}</h2>
    <dl class="facts">${facts.map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
    ${job.description ? `<p class="pass-d">${escapeHtml(job.description.trim())}</p>` : ""}</div>
    <div class="pass-a"><a class="btn plain" data-pass-open href="${escapeHtml(safeUrl(job.url))}" target="_blank" rel="noopener noreferrer">원문 보기</a>
    <button class="btn solid" type="button" data-act="skip">넘기기</button><button class="btn mark" type="button" data-act="keep">${state.saved.has(job.id) ? "저장됨" : "저장하기"}</button></div></div>`;
}

function stepPass(act, byKey = false) {
  const id = state.pass.ids[state.pass.at];
  if (act === "back") {
    state.pass.at = Math.max(0, state.pass.at - 1);
  } else if (id) {
    if (act === "keep" && !state.saved.has(id)) toggleSave(id);
    state.passed.add(id);
    write("hrRadarPassed", [...state.passed].slice(-2000));
    state.pass.at += 1;
  }
  renderControls();
  renderPass();
  const next = byKey ? "[data-pass-open]" : `[data-act="${act}"]`;
  ($("viewPass").querySelector(next) || $("viewPass").querySelector("button"))?.focus({ preventScroll: true });
  $("say").textContent = $("viewPass").querySelector("h2")?.textContent || "";
}

/* 가져오는 곳 */

function renderSources() {
  const active = state.sources.filter((source) => source.status !== "info");
  const failed = active.filter((source) => source.status === "fail");
  const name = (source) => String(source.label || source.id).replace(/\s*(안전망|\(.*\))$/, "");
  const kept = active.filter((source) => source.status === "warn");
  const all = `공고를 가져오는 곳 ${active.length}곳`;
  const summary = failed.length ? `${all} 가운데 ${failed.length}곳을 지금 못 가져옵니다`
    : kept.length ? `${all} 가운데 ${kept.length}곳은 지난 공고를 보여 줍니다` : `${all}이 모두 잘 됩니다`;
  const line = (source) => {
    if (source.status === "fail") return source.last_ok ? `${dateText(time(source.last_ok))}부터 못 가져옴` : "못 가져옴";
    return source.status === "warn" ? `${source.current_count ?? 0}건, 이번에 절반도 못 찾아 지난 공고를 남겨 둠` : `${source.current_count ?? 0}건`;
  };
  const open = $("sources").querySelector("details")?.open;
  $("sources").innerHTML = active.length ? `<details${open ? " open" : ""}><summary>${summary}</summary><ul>${active.map((source) => `<li><b>${escapeHtml(name(source))}</b><span>${escapeHtml(line(source))}</span></li>`).join("")}</ul><p>못 가져오는 곳의 공고는 마지막으로 가져온 것을 그대로 보입니다.</p></details>` : "";
}

/* 글자와 날짜 */

const roleNames = (job) => (job.role || []).map((role) => ROLES[role] || role).join(", ");
const time = (value) => {
  const at = value ? Date.parse(/^\d{4}-\d\d-\d\d$/.test(value) ? `${value}T00:00:00+09:00` : value) : NaN;
  return Number.isNaN(at) ? 8640000000000000 : at;
};
const dayNumber = (at) => Math.floor((at + KST) / DAY);
const weekNumber = (day) => Math.floor((day + 3) / 7);
const dateOf = (day) => new Date(day * DAY);
const monthDay = (day) => `${dateOf(day).getUTCMonth() + 1}월 ${dateOf(day).getUTCDate()}일`;
const dayText = (day) => `${monthDay(day)} ${WEEKDAYS[dateOf(day).getUTCDay()]}요일`;
const weekText = (day) => {
  const first = weekNumber(day) * 7 - 3;
  return `${monthDay(first)}부터 ${monthDay(first + 6)}까지`;
};
const monthText = (day) => {
  const year = dateOf(day).getUTCFullYear();
  return `${year === dateOf(dayNumber(Date.now())).getUTCFullYear() ? "" : `${year}년 `}${dateOf(day).getUTCMonth() + 1}월`;
};
const dateText = (at) => monthDay(dayNumber(at));

function checkedText() {
  const at = Date.parse(state.meta.updated_at || "");
  if (Number.isNaN(at)) return "";
  const days = dayNumber(Date.now()) - dayNumber(at);
  const clock = new Date(at + KST).toISOString().slice(11, 16);
  if (days <= 0) return `오늘 ${clock}에 확인`;
  return days === 1 ? `어제 ${clock}에 확인` : `${dateText(at)}에 마지막으로 확인`;
}

function dueText(deadline) {
  if (!deadline) return { text: "", hot: false };
  const day = dayNumber(time(deadline));
  const left = day - dayNumber(Date.now());
  if (left < 0) return { text: "마감 지남", hot: false };
  if (left === 0) return { text: "오늘 마감", hot: true };
  if (left === 1) return { text: "내일 마감", hot: true };
  return left <= 14 ? { text: `${left}일 남음`, hot: left <= 3 } : { text: `${monthDay(day)} 마감`, hot: false };
}

function expText(job) {
  const { exp_min: min, exp_max: max } = job;
  if (!knowsExp(job)) return "";
  if (min === 0) return max ? `신입부터 경력 ${max}년` : max === 0 ? "신입" : "신입 이상";
  if (Number.isFinite(min) && Number.isFinite(max) && min !== max) return `경력 ${min}년에서 ${max}년`;
  return Number.isFinite(min) ? `경력 ${min}년 이상` : `경력 ${max}년 이하`;
}

/* 누르기 */

function show(view) {
  state.view = view;
  if (view === "pass") startPass();
  writeAddress(true);
  render();
  scrollTo(0, 0);
  $("main").focus({ preventScroll: true });
}

function filter(change) {
  Object.assign(state, change, { older: false });
  if (state.view === "pass") startPass();
  if (state.view === "saved") state.view = "list";
  writeAddress();
  render();
}

function clearAll() {
  filter({ roles: new Set(), grade: "all", exp: "", type: "all", group: "all", sort: "latest", query: "", review: false });
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-view], [data-act], [data-role], [data-save], [data-open], [data-pass-open]");
  if (!target) return;
  const { view, act, role } = target.dataset;
  const id = target.closest("[data-id]")?.dataset.id;
  if (view) show(view);
  else if ("save" in target.dataset) toggleSave(id);
  else if ("open" in target.dataset) markOpened(id);
  else if ("passOpen" in target.dataset) markOpened(state.pass.ids[state.pass.at]);
  else if (role !== undefined) {
    const roles = new Set(role ? state.roles : []);
    if (role && !roles.delete(role)) roles.add(role);
    filter({ roles });
  } else if (act === "clear") clearAll();
  else if (act === "retry") load();
  else if (act === "list") show("list");
  else if (act === "older") {
    const seen = $("viewList").querySelectorAll(".row").length;
    state.older = true;
    renderList();
    $("viewList").querySelectorAll(".row-a")[seen]?.focus({ preventScroll: true });
  } else stepPass(act);
});

$("q").addEventListener("input", (event) => filter({ query: event.target.value.trim() }));
$("cond").addEventListener("change", (event) => {
  const { name, id, value, checked } = event.target;
  if (name === "grade") filter({ grade: value });
  else filter({ [id]: id === "review" ? checked : value });
});
document.querySelector(".skip").addEventListener("click", (event) => { event.preventDefault(); $("main").focus(); });
$("condClear").addEventListener("click", clearAll);
$("condOpen").addEventListener("click", () => $("condSheet").showModal());
for (const id of ["condClose", "condDone"]) $(id).addEventListener("click", () => $("condSheet").close());
$("condSheet").addEventListener("click", (event) => { if (event.target === $("condSheet")) $("condSheet").close(); });
wide.addEventListener("change", placeConditions);
addEventListener("popstate", () => { readAddress(); render(); });

document.addEventListener("keydown", (event) => {
  if (event.ctrlKey || event.metaKey || event.altKey || /^(INPUT|SELECT)$/.test(event.target.tagName) || $("condSheet").open) return;
  if (state.view === "pass") {
    const act = { j: "skip", k: "back", b: "keep" }[event.key];
    if (act) stepPass(act, true);
    return;
  }
  const links = [...document.querySelectorAll("main a.row-a")];
  const at = links.indexOf(document.activeElement?.closest(".row")?.querySelector("a.row-a"));
  if (event.key === "j" || event.key === "k") {
    const next = links[event.key === "j" ? at + 1 : Math.max(0, at - 1)];
    next?.focus();
    next?.scrollIntoView({ block: "nearest" });
  }
  if (event.key === "b" && at >= 0) toggleSave(links[at].closest(".row").dataset.id);
});

// 공고 링크는 http(s) 주소만 연다
function safeUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : "#";
  } catch {
    return "#";
  }
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

load();
