
import React, { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useForm, Controller } from "react-hook-form";
import {
  BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer,
  LineChart, Line, PieChart, Pie, Cell, Legend, AreaChart, Area,
  CartesianGrid
} from "recharts";
import {
  Files, Folder, Trash2, Users, LogOut, Plus, Upload,
  Search, Pencil, X, RotateCcw, ChartNoAxesCombined,
  ChartColumnIncreasing, LayoutDashboard, FileText, Filter,
  ChevronLeft, ChevronRight, Save, Trash, Eye, EyeOff,
  User, Lock, NotebookPen, Sparkles, ChevronDown, Check,
  AlertTriangle, Home, CheckCircle2, XCircle, Percent
} from "lucide-react";

const API = "/api";
const colors = ["#8b5cf6", "#06b6d4", "#f59e0b", "#10b981", "#f97316", "#ec4899"];
const gridStroke = "#eef0f5";
const axisTick = { fill: "#9692a5", fontSize: 11 };
// Room around the pie so the % labels drawn outside the slices are not clipped.
const PIE_MARGIN = { top: 12, right: 12, bottom: 4, left: 12 };
// With more slices than this, the gaps between slices are made thinner.
const PIE_MANY_SLICES = 8;
// Above this many slices the pie gets no % labels (they can't be laid out
// readably); the list next to the pie shows every value instead.
const PIE_LABEL_MAX_SLICES = 14;
// Vertical space between two % labels on the same side of a pie.
const PIE_LABEL_GAP = 15;

// Middle angle of every slice, computed the way Recharts lays out a full pie
// (start at 0 degrees, counter-clockwise, padding before each non-zero slice).
function pieMidAngles(values, paddingAngle) {
  const sum = values.reduce((total, v) => total + v, 0) || 1;
  const nonZero = values.filter(v => v !== 0).length;
  const realTotal = 360 - nonZero * paddingAngle;
  const mids = [];
  let end = 0;
  values.forEach((v, i) => {
    const start = i ? end + (v !== 0 ? paddingAngle : 0) : 0;
    end = start + (v / sum) * realTotal;
    mids.push((start + end) / 2);
  });
  return mids;
}

// Place one label per slice: left or right of the pie, as close as possible to
// its slice, pushed apart vertically so labels never overlap.
function layoutPieLabels(mids, cx, cy, radius) {
  const top = 8;
  const bottom = 2 * cy - 8;
  const items = mids.map((angle, index) => {
    const rad = (angle * Math.PI) / 180;
    const cos = Math.cos(rad);
    const sin = -Math.sin(rad);              // screen y grows downwards
    return { index, right: cos >= 0, wanted: cy + (radius + 16) * sin };
  });
  const placed = [];
  for (const right of [true, false]) {
    const side = items.filter(item => item.right === right).sort((a, b) => a.wanted - b.wanted);
    const gap = Math.min(PIE_LABEL_GAP, (bottom - top) / Math.max(side.length - 1, 1));
    side.forEach((item, k) => { item.y = Math.max(item.wanted, k ? side[k - 1].y + gap : top); });
    for (let k = side.length - 1; k >= 0; k--) {
      side[k].y = Math.min(side[k].y, k < side.length - 1 ? side[k + 1].y - gap : bottom);
    }
    side.forEach(item => { item.fontSize = Math.max(9, Math.min(12, gap - 3)); placed[item.index] = item; });
  }
  return placed;
}

// Label renderer for a pie: every slice gets its %, with a thin line to the slice.
function makePieLabel(values, paddingAngle) {
  const mids = pieMidAngles(values, paddingAngle);
  let cache = null;
  return function PieLabel({ cx, cy, outerRadius, midAngle, index, percent, fill }) {
    const key = `${cx},${cy},${outerRadius}`;
    if (!cache || cache.key !== key) cache = { key, items: layoutPieLabels(mids, cx, cy, outerRadius) };
    const item = cache.items[index];
    if (!item) return null;

    const rad = (midAngle * Math.PI) / 180;
    const cos = Math.cos(rad);
    const sin = -Math.sin(rad);
    const dir = item.right ? 1 : -1;
    const labelX = cx + dir * (outerRadius + 22);
    const points = [
      [cx + (outerRadius + 2) * cos, cy + (outerRadius + 2) * sin],
      [cx + (outerRadius + 10) * cos, cy + (outerRadius + 10) * sin],
      [labelX, item.y]
    ].map(point => point.join(",")).join(" ");
    const share = percent * 100;

    return (
      <g>
        <polyline points={points} fill="none" stroke={fill} strokeOpacity={0.55} strokeWidth={1} />
        <text
          x={labelX + dir * 3}
          y={item.y}
          fill={fill}
          textAnchor={item.right ? "start" : "end"}
          dominantBaseline="central"
          fontSize={item.fontSize}
        >
          {share > 0 && share < 1 ? "<1%" : `${Math.round(share)}%`}
        </text>
      </g>
    );
  };
}

// Survive a page refresh:
// - the current page (per browser tab) lives in sessionStorage;
// - the open popup lives in the URL query (?modal=...), see setModalQuery;
// - the note editor's text is autosaved as a draft on the backend (/api/drafts),
//   and copied to sessionStorage on every keystroke (EDITOR_BACKUP_KEY), which
//   also covers text typed before a title and the last ~second before a refresh.
const PAGE_KEY = "noteflow-page";
const EDITOR_BACKUP_KEY = "noteflow-editor-backup";
const CATEGORY_KEY = "noteflow-viewing-category";
const AUTOSAVE_DELAY_MS = 800;
const MODAL_QUERY_KEYS = ["modal", "note", "draft", "user", "category", "trashed"];

function readJson(storage, key) {
  try {
    return JSON.parse(storage.getItem(key) || "null");
  } catch {
    return null;
  }
}

// Write the open popup into the URL without adding a history entry.
// replace = true drops the previous popup params first.
function setModalQuery(params, replace = true) {
  const url = new URL(window.location.href);
  if (replace) MODAL_QUERY_KEYS.forEach(key => url.searchParams.delete(key));
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value === null || value === undefined || value === "") url.searchParams.delete(key);
    else url.searchParams.set(key, String(value));
  });
  window.history.replaceState(window.history.state, "", url);
}

function noteFormToPayload(values) {
  return {
    title: (values.title || "").trim(),
    content: values.content || "",
    category_id: values.category ? Number(values.category) : null
  };
}

function App() {
  const [token, setToken] = useState(localStorage.getItem("token") || "");
  const [me, setMe] = useState(null);
  const [checkingAuth, setCheckingAuth] = useState(() => !!localStorage.getItem("token"));
  const [page, setPage] = useState(() => {
    const saved = sessionStorage.getItem(PAGE_KEY) || "All Notes";
    // "Category Notes" needs the category it was showing; fall back if it is gone.
    if (saved === "Category Notes" && !readJson(sessionStorage, CATEGORY_KEY)) return "Categories";
    return saved;
  });

  const [notes, setNotes] = useState([]);
  const [cats, setCats] = useState([]);
  const [users, setUsers] = useState([]);
  const [stats, setStats] = useState(null);

  const [showPassword, setShowPassword] = useState(false);
  const [loggingIn, setLoggingIn] = useState(false);
  const [error, setError] = useState("");

  const [toasts, setToasts] = useState([]);
  const toastTimers = useRef({});

  const [showEditor, setShowEditor] = useState(false);
  const [editing, setEditing] = useState(null);
  // Autosave: "idle" | "needs-title" | "saving" | "saved" | "error"
  const [saveStatus, setSaveStatus] = useState("idle");
  const [publishing, setPublishing] = useState(false);
  // Refs, so timers and late API responses always see the current values.
  const draftIdRef = useRef(null);        // backend draft of the open editor
  const noteIdRef = useRef(null);         // note being edited (null = new note)
  const editorSessionRef = useRef(0);     // bumped on every open/close of the editor
  const autosaveTimer = useRef(null);
  const autosaveInFlight = useRef(null);  // promise of the running save loop
  const pendingSave = useRef(null);       // latest values waiting to be saved
  const publishingRef = useRef(false);
  const restoredFromUrl = useRef(false);
  const [reading, setReading] = useState(null); // { note, trashed } shown in the read-only viewer
  const [showCategoryModal, setShowCategoryModal] = useState(false);
  const [showUserModal, setShowUserModal] = useState(false);
  const [editingUser, setEditingUser] = useState(null);
  const [confirmDialog, setConfirmDialog] = useState(null);
  const [confirmBusy, setConfirmBusy] = useState(false);

  const [search, setSearch] = useState("");
  const [filterCategory, setFilterCategory] = useState("all");
  const [currentPage, setCurrentPage] = useState(1);
  const pageSize = 10;

  const [viewingCategory, setViewingCategory] = useState(() => readJson(sessionStorage, CATEGORY_KEY));
  const [categorySearch, setCategorySearch] = useState("");

  const [savedCharts, setSavedCharts] = useState([]);
  const [activityPeriod, setActivityPeriod] = useState("daily");

  const loginForm = useForm({ mode: "onBlur", defaultValues: { username: "", password: "" } });
  const noteForm = useForm({ mode: "onBlur", defaultValues: { title: "", content: "", category: "" } });
  const categoryForm = useForm({ mode: "onBlur", defaultValues: { name: "" } });
  const userForm = useForm({ mode: "onBlur", defaultValues: { username: "", password: "", role: "user" } });
  const chartForm = useForm({ mode: "onBlur", defaultValues: { name: "", metric: "daily_activity", type: "bar" } });

  const chartMetric = chartForm.watch("metric");
  const chartType = chartForm.watch("type");

  async function req(path, opts = {}) {
    const headers = {
      ...(opts.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      Authorization: `Bearer ${token}`,
      ...opts.headers
    };

    const response = await fetch(API + path, { ...opts, headers });

    if (!response.ok) {
      let data = {};
      try { data = await response.json(); } catch {}
      throw new Error(data.detail || `Request failed (${response.status})`);
    }

    return response.status === 204 ? null : response.json();
  }

  function pushToast(type, text) {
    const id = Date.now() + Math.random();
    setToasts(t => [...t, { id, type, text }]);
    toastTimers.current[id] = setTimeout(() => dismissToast(id), 4500);
  }

  function dismissToast(id) {
    clearTimeout(toastTimers.current[id]);
    delete toastTimers.current[id];
    setToasts(t => t.filter(x => x.id !== id));
  }

  useEffect(() => {
    const timers = toastTimers.current;
    return () => Object.values(timers).forEach(clearTimeout);
  }, []);

  async function load() {
    if (!token || !me) return;

    const needsNotes = page === "All Notes" || page === "Categories" || page === "Category Notes" || page === "Trash";
    const needsCategories = page === "All Notes" || page === "Categories" || page === "Category Notes" || page === "Analytics";
    const needsAnalytics = page === "Analytics" || page === "Chart Studio";
    const needsUsers = page === "Users" && me.role === "admin";

    try {
      const [noteData, categoryData, analyticsData, userData] = await Promise.all([
        needsNotes ? req(page === "Trash" ? "/trash" : "/notes") : Promise.resolve(null),
        needsCategories ? req("/categories") : Promise.resolve(null),
        needsAnalytics ? req("/analytics") : Promise.resolve(null),
        needsUsers ? req("/users") : Promise.resolve(null)
      ]);

      if (needsNotes) setNotes(noteData);
      if (needsCategories) setCats(categoryData);
      if (needsAnalytics) setStats(analyticsData);
      if (needsUsers) setUsers(userData);
    } catch (e) {
      pushToast("error", e.message);
    }
  }

  useEffect(() => {
    if (!token || me) {
      setCheckingAuth(false);
      return;
    }

    req("/auth/me")
      .then(setMe)
      .catch(() => logout())
      .finally(() => setCheckingAuth(false));
  }, [token]);

  useEffect(() => {
    if (me) load();
  }, [me, page]);

  // Remember the current page and category so a refresh stays where you were.
  useEffect(() => {
    sessionStorage.setItem(PAGE_KEY, page);
  }, [page]);

  useEffect(() => {
    if (viewingCategory) sessionStorage.setItem(CATEGORY_KEY, JSON.stringify(viewingCategory));
    else sessionStorage.removeItem(CATEGORY_KEY);
  }, [viewingCategory]);

  // A non-admin must never land on the admin-only page restored from storage.
  useEffect(() => {
    if (me && page === "Users" && me.role !== "admin") setPage("All Notes");
  }, [me, page]);

  // After login or a refresh: reopen the popup named in the URL, once.
  useEffect(() => {
    if (!me || restoredFromUrl.current) return;
    restoredFromUrl.current = true;
    restoreModalFromUrl();
  }, [me]);

  async function restoreModalFromUrl() {
    const query = new URLSearchParams(window.location.search);
    const modal = query.get("modal");
    if (!modal) return;

    const id = key => {
      const value = Number(query.get(key));
      return Number.isInteger(value) && value > 0 ? value : null;
    };

    try {
      const backup = readJson(sessionStorage, EDITOR_BACKUP_KEY);
      const urlNoteId = modal === "edit-note" ? id("note") : null;
      if ((modal === "new-note" || modal === "edit-note") && backup?.values && (backup.noteId ?? null) === urlNoteId) {
        // Reuse the backend draft only if it still exists.
        let draftId = id("draft");
        if (draftId) {
          try { await req(`/drafts/${draftId}`); } catch { draftId = null; }
        }
        openEditorWith({ note: urlNoteId ? { id: urlNoteId } : null, values: backup.values, draftId });
        // The backup may be newer than the backend draft: save it now.
        if (backup.values.title?.trim()) queueDraftSave(backup.values);
        return;
      }
      if ((modal === "new-note" || modal === "edit-note") && id("draft")) {
        const draft = await req(`/drafts/${id("draft")}`);
        openEditorWith({
          note: draft.note_id ? { id: draft.note_id } : null,
          values: {
            title: draft.title,
            content: draft.content,
            category: draft.category_id ? String(draft.category_id) : ""
          },
          draftId: draft.id,
          status: "saved"
        });
        return;
      }
      if (modal === "new-note") {
        openCreate(id("category"));
        return;
      }
      if (modal === "edit-note" && id("note")) {
        openEdit(await req(`/notes/${id("note")}`));
        return;
      }
      if (modal === "view-note" && id("note")) {
        if (query.get("trashed")) {
          const note = (await req("/trash")).find(n => n.id === id("note"));
          if (note) {
            openReader(note, true);
            return;
          }
        } else {
          openReader(await req(`/notes/${id("note")}`));
          return;
        }
      }
      if (modal === "new-category") {
        openCategoryModal();
        return;
      }
      if (modal === "new-user" && me.role === "admin") {
        openUserModal();
        return;
      }
      if (modal === "edit-user" && me.role === "admin" && id("user")) {
        const user = (await req("/users")).find(u => u.id === id("user"));
        if (user) {
          openEditUser(user);
          return;
        }
      }
    } catch {
      // Draft or note no longer exists: just show the page.
    }
    setModalQuery(null);
  }

  // ---------- Note editor autosave (debounced, one request at a time) ----------

  // Save the latest values as a backend draft. Saves never overlap: values that
  // arrive while a request runs are sent right after it, so the first "create"
  // can never be duplicated by a second one.
  function queueDraftSave(values) {
    pendingSave.current = values;
    if (autosaveInFlight.current) return autosaveInFlight.current;

    const session = editorSessionRef.current;
    const run = (async () => {
      while (pendingSave.current && session === editorSessionRef.current) {
        const next = pendingSave.current;
        pendingSave.current = null;
        const existingId = draftIdRef.current;
        setSaveStatus("saving");
        try {
          const draft = await req("/drafts", {
            method: "PUT",
            body: JSON.stringify({ id: existingId, note_id: noteIdRef.current, ...noteFormToPayload(next) })
          });
          if (session !== editorSessionRef.current) {
            // The editor was closed meanwhile: a draft created now is unwanted.
            if (!existingId) req(`/drafts/${draft.id}`, { method: "DELETE" }).catch(() => {});
            return;
          }
          if (!existingId) setModalQuery({ draft: draft.id }, false);
          draftIdRef.current = draft.id;
          setSaveStatus("saved");
        } catch {
          if (session === editorSessionRef.current) setSaveStatus("error");
        }
      }
    })();

    autosaveInFlight.current = run.finally(() => { autosaveInFlight.current = null; });
    return autosaveInFlight.current;
  }

  // While the editor is open, every change restarts the debounce timer.
  useEffect(() => {
    if (!showEditor) return;
    const session = editorSessionRef.current;

    const subscription = noteForm.watch(values => {
      if (session !== editorSessionRef.current || publishingRef.current) return;
      sessionStorage.setItem(EDITOR_BACKUP_KEY, JSON.stringify({
        noteId: noteIdRef.current,
        values: { title: values.title || "", content: values.content || "", category: values.category || "" }
      }));
      clearTimeout(autosaveTimer.current);
      if (!values.title?.trim()) {
        setSaveStatus("needs-title");
        return;
      }
      autosaveTimer.current = setTimeout(() => {
        if (session === editorSessionRef.current) queueDraftSave(noteForm.getValues());
      }, AUTOSAVE_DELAY_MS);
    });

    return () => {
      subscription.unsubscribe();
      clearTimeout(autosaveTimer.current);
    };
  }, [showEditor]);

  // Open the editor in a fresh session (new note, edit, or restored draft).
  function openEditorWith({ note, values, draftId = null, status }) {
    editorSessionRef.current += 1;
    clearTimeout(autosaveTimer.current);
    pendingSave.current = null;
    draftIdRef.current = draftId;
    noteIdRef.current = note ? note.id : null;
    setReading(null);
    setEditing(note);
    noteForm.reset(values);
    sessionStorage.setItem(EDITOR_BACKUP_KEY, JSON.stringify({ noteId: noteIdRef.current, values }));
    setSaveStatus(status ??(values.title.trim() ? "idle" : "needs-title"));
    setModalQuery(
      note
        ? { modal: "edit-note", note: note.id, draft: draftId }
        : { modal: "new-note", category: values.category, draft: draftId }
    );
    setShowEditor(true);
  }

  // Close the editor. Cancel, X, Escape and the backdrop discard the draft;
  // after a successful save the draft is already gone (draftIdRef is null).
  function closeEditor({ afterPublish = false } = {}) {
    // Don't discard the draft while "Save note" is still publishing it.
    if (publishingRef.current && !afterPublish) return;
    editorSessionRef.current += 1;   // stops pending timers and late responses
    clearTimeout(autosaveTimer.current);
    pendingSave.current = null;
    const draftId = draftIdRef.current;
    draftIdRef.current = null;
    noteIdRef.current = null;
    if (draftId) req(`/drafts/${draftId}`, { method: "DELETE" }).catch(() => {});
    sessionStorage.removeItem(EDITOR_BACKUP_KEY);
    setShowEditor(false);
    setEditing(null);
    setSaveStatus("idle");
    setModalQuery(null);
  }

  useEffect(() => {
    if (!me) return;

    const key = `noteflow-charts-${me.id}`;
    try {
      setSavedCharts(JSON.parse(localStorage.getItem(key) || "[]"));
    } catch {
      setSavedCharts([]);
    }
  }, [me]);

  function persistCharts(next) {
    setSavedCharts(next);
    if (me) {
      localStorage.setItem(`noteflow-charts-${me.id}`, JSON.stringify(next));
    }
  }

  function logout() {
    // Page and open popup are per session and must not carry over to another
    // user. A backend draft left open is removed by the startup cleanup.
    sessionStorage.removeItem(PAGE_KEY);
    sessionStorage.removeItem(CATEGORY_KEY);
    sessionStorage.removeItem(EDITOR_BACKUP_KEY);
    setModalQuery(null);
    setPage("All Notes");
    setViewingCategory(null);
    editorSessionRef.current += 1;
    clearTimeout(autosaveTimer.current);
    pendingSave.current = null;
    draftIdRef.current = null;
    noteIdRef.current = null;
    setShowEditor(false);
    setEditing(null);
    setReading(null);
    setShowCategoryModal(false);
    setShowUserModal(false);
    setEditingUser(null);
    setSaveStatus("idle");
    localStorage.removeItem("token");
    setToken("");
    setMe(null);
    setCheckingAuth(false);
    setNotes([]);
    setStats(null);
  }

  async function login(values) {
    setError("");
    setLoggingIn(true);

    try {
      const response = await fetch(API + "/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(values)
      });

      const data = await response.json();

      if (!response.ok) throw new Error(data.detail || "Invalid username or password");

      localStorage.setItem("token", data.access_token);
      setToken(data.access_token);
      setMe(data.user);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoggingIn(false);
    }
  }

  function openCreate(presetCategoryId) {
    openEditorWith({
      note: null,
      values: { title: "", content: "", category: presetCategoryId ? String(presetCategoryId) : "" }
    });
  }

  function openCategory(cat) {
    setViewingCategory(cat);
    setCategorySearch("");
    setPage("Category Notes");
  }

  function openReader(note, trashed = false) {
    setReading({ note, trashed });
    setModalQuery({ modal: "view-note", note: note.id, trashed: trashed ? 1 : null });
  }

  function closeReader() {
    setReading(null);
    setModalQuery(null);
  }

  function readerKeyDown(e, note, trashed = false) {
    if (e.target !== e.currentTarget) return; // keys pressed on the row's own buttons
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      openReader(note, trashed);
    }
  }

  function openEdit(note) {
    openEditorWith({
      note,
      values: {
        title: note.title,
        content: note.content,
        category: note.category_id ? String(note.category_id) : ""
      }
    });
  }

  function openCategoryModal() {
    categoryForm.reset({ name: "" });
    setShowCategoryModal(true);
    setModalQuery({ modal: "new-category" });
  }

  function closeCategoryModal() {
    setShowCategoryModal(false);
    setModalQuery(null);
  }

  function openUserModal() {
    setEditingUser(null);
    userForm.reset({ username: "", password: "", role: "user" });
    setShowUserModal(true);
    setModalQuery({ modal: "new-user" });
  }

  function openEditUser(user) {
    setEditingUser(user);
    userForm.reset({ username: user.username, password: "", role: user.role });
    setShowUserModal(true);
    setModalQuery({ modal: "edit-user", user: user.id });
  }

  function closeUserModal() {
    setShowUserModal(false);
    setEditingUser(null);
    setModalQuery(null);
  }

  function deleteUser(user) {
    askConfirm({
      title: "Delete this user?",
      message: `This permanently deletes "${user.username}" along with all of their notes and categories. This cannot be undone.`,
      confirmLabel: "Delete user",
      danger: true,
      onConfirm: async () => {
        try {
          await req(`/users/${user.id}`, { method: "DELETE" });
          pushToast("success", "User deleted successfully.");
          await load();
        } catch (e) {
          pushToast("error", e.message);
        }
      }
    });
  }

  const anyModalOpen = showEditor || showCategoryModal || showUserModal || !!confirmDialog || !!reading;

  useEffect(() => {
    document.body.style.overflow = anyModalOpen ? "hidden" : "";
    return () => { document.body.style.overflow = ""; };
  }, [anyModalOpen]);

  useEffect(() => {
    if (!anyModalOpen) return;

    function onKeyDown(e) {
      if (e.key !== "Escape") return;
      if (confirmDialog) {
        if (!confirmBusy) setConfirmDialog(null);
        return; // close only the top-most dialog
      }
      setReading(null);
      closeEditor();
      setShowCategoryModal(false);
      closeUserModal();
      if (!confirmBusy) setConfirmDialog(null);
    }

    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [anyModalOpen, confirmBusy, confirmDialog]);

  function askConfirm(options) {
    setConfirmDialog(options);
  }

  async function handleConfirmAction() {
    if (!confirmDialog) return;

    setConfirmBusy(true);
    await confirmDialog.onConfirm();
    setConfirmBusy(false);
    setConfirmDialog(null);
  }

  // "Save note": store the final text as the draft, then publish it. The
  // backend creates the note (or updates the edited one) and deletes the draft.
  async function saveNote(values) {
    if (publishingRef.current) return;
    publishingRef.current = true;     // pauses autosave until this finishes
    setPublishing(true);
    clearTimeout(autosaveTimer.current);
    const isEdit = !!noteIdRef.current;

    try {
      if (autosaveInFlight.current) await autosaveInFlight.current;
      pendingSave.current = null;

      const draft = await req("/drafts", {
        method: "PUT",
        body: JSON.stringify({ id: draftIdRef.current, note_id: noteIdRef.current, ...noteFormToPayload(values) })
      });
      draftIdRef.current = draft.id;

      await req(`/drafts/${draft.id}/publish`, { method: "POST" });
      draftIdRef.current = null;      // published: nothing left to discard

      pushToast("success", isEdit ? "Note updated successfully." : "Note created successfully.");
      closeEditor({ afterPublish: true });
      noteForm.reset({ title: "", content: "", category: "" });
      await load();
    } catch (e) {
      pushToast("error", e.message);
    } finally {
      publishingRef.current = false;
      setPublishing(false);
    }
  }

  async function addCategory(values) {
    try {
      await req("/categories", {
        method: "POST",
        body: JSON.stringify({ name: values.name.trim() })
      });

      categoryForm.reset({ name: "" });
      closeCategoryModal();
      pushToast("success", "Category created successfully.");
      await load();
    } catch (e) {
      pushToast("error", e.message);
    }
  }

  async function saveUser(values) {
    try {
      if (editingUser) {
        const payload = {
          username: values.username.trim(),
          role: values.role
        };

        if (values.password) payload.password = values.password;

        await req(`/users/${editingUser.id}`, {
          method: "PUT",
          body: JSON.stringify(payload)
        });
        pushToast("success", "User updated successfully.");
      } else {
        await req("/users", {
          method: "POST",
          body: JSON.stringify({
            username: values.username.trim(),
            password: values.password,
            role: values.role
          })
        });
        pushToast("success", "User created successfully.");
      }

      userForm.reset({ username: "", password: "", role: "user" });
      closeUserModal();
      await load();
    } catch (e) {
      pushToast("error", e.message);
    }
  }

  function removeNote(id) {
    askConfirm({
      title: "Move note to Trash?",
      message: "You can restore it later from the Trash page.",
      confirmLabel: "Move to Trash",
      onConfirm: async () => {
        try {
          await req(`/notes/${id}`, { method: "DELETE" });
          pushToast("success", "Note moved to Trash.");
          await load();
        } catch (e) {
          pushToast("error", e.message);
        }
      }
    });
  }

  async function restore(id) {
    try {
      await req(`/trash/${id}/restore`, { method: "POST" });
      pushToast("success", "Note restored.");
      await load();
    } catch (e) {
      pushToast("error", e.message);
    }
  }

  function permanentDelete(id) {
    askConfirm({
      title: "Permanently delete this note?",
      message: "This action cannot be undone.",
      confirmLabel: "Delete permanently",
      danger: true,
      onConfirm: async () => {
        try {
          await req(`/trash/${id}/permanent`, { method: "DELETE" });
          pushToast("success", "Note permanently deleted.");
          await load();
        } catch (e) {
          pushToast("error", e.message);
        }
      }
    });
  }

  async function upload(e) {
    const file = e.target.files?.[0];
    if (!file) return;

    const form = new FormData();
    form.append("file", file);

    try {
      const result = await req("/import", { method: "POST", body: form });
      pushToast("success", `Import queued. Job ID: ${result.job_id}`);
      setTimeout(load, 2000);
    } catch (e) {
      pushToast("error", e.message);
    }

    e.target.value = "";
  }

  const filteredNotes = useMemo(() => {
    return notes.filter(note => {
      const term = search.toLowerCase();
      const matchesSearch =
        note.title.toLowerCase().includes(term) ||
        (note.content || "").toLowerCase().includes(term);

      const matchesCategory =
        filterCategory === "all" ||
        String(note.category_id || "") === filterCategory;

      return matchesSearch && matchesCategory;
    });
  }, [notes, search, filterCategory]);

  const totalPages = Math.max(1, Math.ceil(filteredNotes.length / pageSize));
  const visibleNotes = filteredNotes.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize
  );

  const categoryPageNotes = useMemo(() => {
    if (!viewingCategory) return [];

    return notes.filter(note => {
      const term = categorySearch.toLowerCase();
      const matchesSearch =
        note.title.toLowerCase().includes(term) ||
        (note.content || "").toLowerCase().includes(term);

      return matchesSearch && note.category_id === viewingCategory.id;
    });
  }, [notes, categorySearch, viewingCategory]);

  const categoryTotalPages = Math.max(1, Math.ceil(categoryPageNotes.length / pageSize));
  const visibleCategoryNotes = categoryPageNotes.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize
  );

  useEffect(() => {
    setCurrentPage(1);
  }, [search, filterCategory, page, categorySearch]);

  const categoryCounts = cats.map(cat => ({
    ...cat,
    count: notes.filter(n => n.category_id === cat.id).length
  }));

  function categoryName(id) {
    return cats.find(c => c.id === id)?.name || "Uncategorized";
  }

  function previewText(text) {
    return (text || "").replace(/\n{2,}/g, "\n").trim();
  }

  function chartData(metric) {
    if (!stats) return [];

    if (metric === "category_distribution") return stats.category_distribution || [];
    if (metric === "daily_activity") return stats.daily_activity || [];
    if (metric === "weekly_activity") return stats.weekly_activity || [];
    if (metric === "monthly_activity") return stats.monthly_activity || [];
    if (metric === "weekday_activity") return stats.weekday_activity || [];
    if (metric === "cumulative_activity") return stats.cumulative_activity || [];
    if (metric === "user_activity") return stats.user_activity || [];

    return [];
  }

  const activityPeriods = [
    { value: "daily", label: "Daily" },
    { value: "weekly", label: "Weekly" },
    { value: "monthly", label: "Monthly" }
  ];

  const activityByPeriod = {
    daily: { data: stats?.daily_activity || [], key: "date" },
    weekly: { data: stats?.weekly_activity || [], key: "week" },
    monthly: { data: stats?.monthly_activity || [], key: "month" }
  };

  // Pies get unreadable past a handful of slices, so fall back to a
  // sorted bar chart with the long tail collapsed into "Other".
  const categoryChart = useMemo(() => {
    const dist = stats?.category_distribution || [];
    if (dist.length <= 6) return { mode: "pie", data: dist };

    const sorted = [...dist].sort((a, b) => b.count - a.count);
    const top = sorted.slice(0, 5);
    const otherCount = sorted.slice(5).reduce((sum, c) => sum + c.count, 0);
    return { mode: "bar", data: otherCount > 0 ? [...top, { category: "Other", count: otherCount }] : top };
  }, [stats]);

  // Same idea for users: show the top accounts and roll everyone else
  // into "Others" so the chart still reads with a large team.
  const userChart = useMemo(() => {
    const rows = stats?.user_activity || [];
    if (rows.length <= 8) return rows;

    const top = rows.slice(0, 8);
    const other = rows.slice(8).reduce((acc, r) => ({
      username: "Others",
      count: acc.count + (r.count || 0),
      trash_count: acc.trash_count + (r.trash_count || 0)
    }), { username: "Others", count: 0, trash_count: 0 });

    return [...top, other];
  }, [stats]);

  const trashRate = stats && (stats.total_notes + stats.trash_count) > 0
    ? Math.round((stats.trash_count / (stats.total_notes + stats.trash_count)) * 100)
    : 0;

  function saveChart(values) {
    const chart = {
      id: Date.now(),
      name: values.name.trim(),
      metric: values.metric,
      type: values.type
    };

    persistCharts([...savedCharts, chart]);
    chartForm.reset({ name: "", metric: values.metric, type: values.type });
    pushToast("success", "Chart configuration saved.");
  }

  function deleteChart(id) {
    persistCharts(savedCharts.filter(c => c.id !== id));
    pushToast("success", "Chart removed.");
  }

  if (token && checkingAuth) {
    return (
      <main className="login">
        <div className="auth-loader">
          <div className="logo">✦ NoteFlow</div>
          <span className="spinner" />
        </div>
      </main>
    );
  }

  if (!token || !me) {
    return (
      <>
      <main className="login">
        <div className="login-shell">
          <section className="login-showcase">
            <span className="blob blob-a" />
            <span className="blob blob-b" />
            <div className="showcase-content">
              <div className="logo logo-light">✦ NoteFlow</div>
              <h1>Your ideas, organized.</h1>
              <p>Capture notes, tag them by category and track your activity, all in one calm workspace.</p>
              <ul className="showcase-points">
                <li><NotebookPen size={18} /> Write and organize notes effortlessly</li>
                <li><Folder size={18} /> Group ideas into categories</li>
                <li><Sparkles size={18} /> Visualize activity with analytics</li>
              </ul>
            </div>
          </section>

          <section className="login-form-side">
            <form className="login-card" onSubmit={loginForm.handleSubmit(login)} noValidate>
              <div className="logo login-logo-mobile">✦ NoteFlow</div>
              <h2>Welcome back</h2>
              <p>Sign in to continue to your workspace.</p>

              <label>Username</label>
              <div className="input-group">
                <User size={17} className="input-icon" />
                <input
                  className="has-icon"
                  placeholder="Enter your username"
                  autoFocus
                  autoComplete="username"
                  {...loginForm.register("username", { required: "Username is required" })}
                />
              </div>
              {loginForm.formState.errors.username && (
                <small className="error">{loginForm.formState.errors.username.message}</small>
              )}

              <label>Password</label>
              <div className="input-group">
                <Lock size={17} className="input-icon" />
                <input
                  className="has-icon has-trailing-icon"
                  type={showPassword ? "text" : "password"}
                  placeholder="Enter your password"
                  autoComplete="current-password"
                  {...loginForm.register("password", { required: "Password is required" })}
                />
                <button
                  type="button"
                  className="password-toggle"
                  onClick={() => setShowPassword(s => !s)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  title={showPassword ? "Hide password" : "Show password"}
                >
                  {showPassword ? <EyeOff size={17} /> : <Eye size={17} />}
                </button>
              </div>
              {loginForm.formState.errors.password && (
                <small className="error">{loginForm.formState.errors.password.message}</small>
              )}

              <button className="primary full" disabled={loggingIn}>
                {loggingIn ? "Signing in..." : "Sign in"}
              </button>

              {error && <small className="error">{error}</small>}
            </form>
          </section>
        </div>
      </main>
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
      </>
    );
  }

  const navigation = [
    { name: "All Notes", icon: Files, group: "WORKSPACE" },
    { name: "Categories", icon: Folder, group: "WORKSPACE" },
    { name: "Trash", icon: Trash2, group: "WORKSPACE" },
    ...(me.role === "admin" ? [{ name: "Users", icon: Users, group: "WORKSPACE" }] : []),
    { name: "Analytics", icon: ChartNoAxesCombined, group: "INSIGHTS" },
    { name: "Chart Studio", icon: ChartColumnIncreasing, group: "INSIGHTS" }
  ];

  const pageTitle = page === "Category Notes"
    ? `${viewingCategory?.name || "Category"} notes`
    : {
      "All Notes": "Your notes, all in one place.",
      Categories: "Organize your thoughts.",
      Trash: "Recently deleted notes.",
      Users: "Manage your users.",
      Analytics: "Understand your activity.",
      "Chart Studio": "Build your own charts."
    }[page];

  const breadcrumbGroup = navigation.find(item => item.name === page)?.group === "INSIGHTS"
    ? "Insights"
    : "Workspace";

  return (
    <>
    <div className="layout">
      <aside className="sidebar">
        <div className="logo">✦ NoteFlow</div>

        {["WORKSPACE", "INSIGHTS"].map(group => (
          <div className="nav-group" key={group}>
            <div className="nav-heading">{group}</div>

            {navigation.filter(item => item.group === group).map(item => {
              const Icon = item.icon;
              return (
                <button
                  key={item.name}
                  className={`nav ${page === item.name || (page === "Category Notes" && item.name === "Categories") ? "active" : ""}`}
                  onClick={() => setPage(item.name)}
                >
                  <span className="nav-icon"><Icon size={17} /></span>
                  {item.name}
                </button>
              );
            })}
          </div>
        ))}

        <div className="account">
          <div className="account-avatar">{me.username.slice(0, 1).toUpperCase()}</div>
          <div className="account-info">
            <b>{me.username}</b>
            <small>{me.role}</small>
          </div>
          <button className="signout" onClick={logout}>
            <LogOut size={16} /> Sign out
          </button>
        </div>
      </aside>

      <main className="content">
        <header className="topbar">
          <nav className="breadcrumb" aria-label="Breadcrumb">
            <button
              type="button"
              className="breadcrumb-crumb breadcrumb-home"
              onClick={() => setPage("All Notes")}
            >
              <Home size={14} /> Home
            </button>
            <ChevronRight size={13} className="breadcrumb-sep" />
            {page === "Category Notes" ? (
              <>
                <button
                  type="button"
                  className="breadcrumb-crumb breadcrumb-home"
                  onClick={() => setPage("Categories")}
                >
                  Categories
                </button>
                <ChevronRight size={13} className="breadcrumb-sep" />
                <span className="breadcrumb-crumb breadcrumb-current" aria-current="page">
                  {viewingCategory?.name}
                </span>
              </>
            ) : (
              <>
                <span className="breadcrumb-crumb breadcrumb-group">{breadcrumbGroup}</span>
                <ChevronRight size={13} className="breadcrumb-sep" />
                <span className="breadcrumb-crumb breadcrumb-current" aria-current="page">{page}</span>
              </>
            )}
          </nav>
          <div className="system-status"><i /> All systems operational</div>
        </header>

        <div className="page-heading">
          <div>
            <h1>{pageTitle}</h1>
            <p className="muted">
              {page === "All Notes"
                ? "Capture, organize and find your important ideas."
                : page === "Category Notes"
                ? `Notes filed under "${viewingCategory?.name || ""}".`
                : "Your NoteFlow workspace."}
            </p>
          </div>

          {page === "All Notes" && (
            <button className="primary" onClick={() => openCreate()}>
              <Plus size={17} /> New note
            </button>
          )}

          {page === "Categories" && (
            <button className="primary" onClick={openCategoryModal}>
              <Plus size={17} /> New category
            </button>
          )}

          {page === "Category Notes" && viewingCategory && (
            <button className="primary" onClick={() => openCreate(viewingCategory.id)}>
              <Plus size={17} /> New note
            </button>
          )}

          {page === "Users" && me.role === "admin" && (
            <button className="primary" onClick={openUserModal}>
              <Plus size={17} /> New user
            </button>
          )}
        </div>

        {showEditor && (
          <Modal title={editing ? "Edit note" : "Create a note"} onClose={() => closeEditor()}>
            <form onSubmit={noteForm.handleSubmit(saveNote)} noValidate>
              <label>Note title</label>
              <input
                placeholder="Give your note a title"
                autoFocus
                {...noteForm.register("title", {
                  required: "Title is required",
                  maxLength: { value: 120, message: "Title must be at most 120 characters" }
                })}
              />
              {noteForm.formState.errors.title && (
                <small className="error">{noteForm.formState.errors.title.message}</small>
              )}

              <label>Note content</label>
              <textarea
                placeholder="Write your thoughts here..."
                rows={9}
                {...noteForm.register("content", {
                  maxLength: { value: 5000, message: "Content must be at most 5000 characters" }
                })}
              />
              {noteForm.formState.errors.content && (
                <small className="error">{noteForm.formState.errors.content.message}</small>
              )}

              <label>Category</label>
              <Controller
                name="category"
                control={noteForm.control}
                render={({ field }) => (
                  <Select
                    value={field.value}
                    onChange={field.onChange}
                    placeholder="No category"
                    options={[
                      { value: "", label: "No category" },
                      ...cats.map(c => ({ value: String(c.id), label: c.name }))
                    ]}
                  />
                )}
              />

              <div className="modal-actions">
                <span className={`autosave-status ${saveStatus}`} aria-live="polite">
                  {{
                    "needs-title": "Add a title to start autosaving",
                    saving: "Saving draft...",
                    saved: "Draft saved",
                    error: "Couldn't save draft"
                  }[saveStatus] || ""}
                </span>
                <button type="button" className="secondary" onClick={() => closeEditor()}>Cancel</button>
                <button className="primary" disabled={publishing}>
                  <Save size={16} /> {publishing ? "Saving..." : editing ? "Save changes" : "Save note"}
                </button>
              </div>
            </form>
          </Modal>
        )}

        {reading && (
          <Modal title={reading.note.title} onClose={closeReader} className="reader-modal">
            <div className="note-reader-meta">
              {!reading.trashed && <span className="category-pill">{categoryName(reading.note.category_id)}</span>}
              {reading.trashed && <span className="category-pill trashed-pill">In trash</span>}
              <span>Note #{reading.note.id}</span>
              <span>{new Date(reading.note.created_at).toLocaleString()}</span>
            </div>

            <NoteBody text={reading.note.content} />

            <div className="modal-actions">
              <button type="button" className="secondary" onClick={closeReader}>Close</button>
              {reading.trashed ? (
                <button
                  type="button"
                  className="primary"
                  onClick={() => { const id = reading.note.id; closeReader(); restore(id); }}
                >
                  <RotateCcw size={16} /> Restore
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => { const id = reading.note.id; closeReader(); removeNote(id); }}
                  >
                    <Trash2 size={16} /> Move to trash
                  </button>
                  <button type="button" className="primary" onClick={() => openEdit(reading.note)}>
                    <Pencil size={16} /> Edit
                  </button>
                </>
              )}
            </div>
          </Modal>
        )}

        {showCategoryModal && (
          <Modal title="Create a category" onClose={closeCategoryModal}>
            <form onSubmit={categoryForm.handleSubmit(addCategory)} noValidate>
              <label>Category name</label>
              <input
                placeholder="e.g. Personal, Work, Ideas"
                autoFocus
                {...categoryForm.register("name", {
                  required: "Category name is required",
                  maxLength: { value: 80, message: "Category name must be at most 80 characters" },
                  validate: v => v.trim().length > 0 || "Category name cannot be empty"
                })}
              />
              {categoryForm.formState.errors.name && (
                <small className="error">{categoryForm.formState.errors.name.message}</small>
              )}

              <div className="modal-actions">
                <button type="button" className="secondary" onClick={closeCategoryModal}>Cancel</button>
                <button className="primary"><Plus size={16} /> Add category</button>
              </div>
            </form>
          </Modal>
        )}

        {showUserModal && me.role === "admin" && (
          <Modal title={editingUser ? "Edit user" : "Create user"} onClose={closeUserModal}>
            <form onSubmit={userForm.handleSubmit(saveUser)} noValidate>
              <label>Username</label>
              <input
                placeholder="Username"
                autoFocus
                {...userForm.register("username", {
                  required: "Username is required",
                  minLength: { value: 3, message: "Username must be at least 3 characters" }
                })}
              />
              {userForm.formState.errors.username && (
                <small className="error">{userForm.formState.errors.username.message}</small>
              )}

              <label>{editingUser ? "New password (leave blank to keep current)" : "Temporary password"}</label>
              <input
                placeholder={editingUser ? "Leave blank to keep current password" : "Temporary password"}
                type="password"
                {...userForm.register("password", {
                  required: editingUser ? false : "Password is required",
                  minLength: { value: 6, message: "Password must be at least 6 characters" }
                })}
              />
              {userForm.formState.errors.password && (
                <small className="error">{userForm.formState.errors.password.message}</small>
              )}

              <label>Role</label>
              <Controller
                name="role"
                control={userForm.control}
                render={({ field }) => (
                  <Select
                    value={field.value}
                    onChange={field.onChange}
                    options={[
                      { value: "user", label: "User" },
                      { value: "admin", label: "Admin" }
                    ]}
                  />
                )}
              />

              <div className="modal-actions">
                <button type="button" className="secondary" onClick={closeUserModal}>Cancel</button>
                <button className="primary">
                  {editingUser ? <><Save size={16} /> Save changes</> : <><Plus size={16} /> Create user</>}
                </button>
              </div>
            </form>
          </Modal>
        )}

        {confirmDialog && (
          <ConfirmDialog
            title={confirmDialog.title}
            message={confirmDialog.message}
            confirmLabel={confirmDialog.confirmLabel}
            danger={confirmDialog.danger}
            busy={confirmBusy}
            onConfirm={handleConfirmAction}
            onCancel={() => { if (!confirmBusy) setConfirmDialog(null); }}
          />
        )}

        {page === "All Notes" && (
          <>
            <div className="notes-toolbar">
              <div className="search-box">
                <Search size={18} />
                <input
                  placeholder="Search notes by title or content..."
                  value={search}
                  onChange={e => setSearch(e.target.value)}
                />
              </div>

              <div className="filter-box">
                <Filter size={17} />
                <Select
                  value={filterCategory}
                  onChange={setFilterCategory}
                  options={[
                    { value: "all", label: "All categories" },
                    ...cats.map(c => ({ value: String(c.id), label: c.name })),
                    { value: "", label: "Uncategorized" }
                  ]}
                />
              </div>

              <label className="import-button">
                <Upload size={16} /> Import
                <input type="file" accept=".csv,.json" onChange={upload} />
              </label>
            </div>

            <div className="section-summary">
              <div>
                <h2>All notes</h2>
                <p>{filteredNotes.length} notes found</p>
              </div>
              <span>{notes.length} total notes</span>
            </div>

            {visibleNotes.length === 0 ? (
              <EmptyState
                title="No notes found"
                text="Try another search or create your first note."
                actionLabel="New note"
                onAction={() => openCreate()}
              />
            ) : (
              <div className="note-list">
                {visibleNotes.map(note => (
                  <article
                    className="note-row clickable"
                    key={note.id}
                    role="button"
                    tabIndex={0}
                    title="Open note"
                    onClick={() => openReader(note)}
                    onKeyDown={e => readerKeyDown(e, note)}
                  >
                    <div className="note-icon"><FileText size={20} /></div>
                    <div className="note-main">
                      <div className="note-title-line">
                        <h3>{note.title}</h3>
                        <span className="category-pill">{categoryName(note.category_id)}</span>
                      </div>
                      <p className="note-content">{previewText(note.content) || "No content added."}</p>
                      <small>Note #{note.id} · {new Date(note.created_at).toLocaleString()}</small>
                    </div>
                    <div className="note-actions" onClick={e => e.stopPropagation()}>
                      <button className="icon-button" title="Edit note" onClick={() => openEdit(note)}>
                        <Pencil size={16} />
                      </button>
                      <button className="icon-button danger-icon" title="Move to trash" onClick={() => removeNote(note.id)}>
                        <Trash2 size={16} />
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            )}

            <div className="pagination">
              <span>Page {currentPage} of {totalPages}</span>
              <div>
                <button className="secondary" disabled={currentPage <= 1} onClick={() => setCurrentPage(p => p - 1)}>
                  <ChevronLeft size={16} /> Previous
                </button>
                <button className="secondary" disabled={currentPage >= totalPages} onClick={() => setCurrentPage(p => p + 1)}>
                  Next <ChevronRight size={16} />
                </button>
              </div>
            </div>
          </>
        )}

        {page === "Categories" && (
          <>
            <div className="section-summary">
              <div><h2>Your categories</h2><p>Categories belonging to your account</p></div>
              <span>{cats.length} categories</span>
            </div>

            {categoryCounts.length === 0 ? (
              <EmptyState
                title="No categories yet"
                text="Create a category to start organizing your notes."
                actionLabel="Create category"
                onAction={openCategoryModal}
              />
            ) : (
              <div className="category-grid">
                {categoryCounts.map(cat => (
                  <button
                    className="category-card"
                    key={cat.id}
                    onClick={() => openCategory(cat)}
                  >
                    <div className="category-card-icon"><Folder size={23} /></div>
                    <h3>{cat.name}</h3>
                    <p>{cat.count} {cat.count === 1 ? "note" : "notes"}</p>
                    <span>View notes →</span>
                  </button>
                ))}
              </div>
            )}
          </>
        )}

        {page === "Category Notes" && viewingCategory && (
          <>
            <div className="notes-toolbar">
              <div className="search-box">
                <Search size={18} />
                <input
                  placeholder="Search notes by title or content..."
                  value={categorySearch}
                  onChange={e => setCategorySearch(e.target.value)}
                />
              </div>
            </div>

            <div className="section-summary">
              <div>
                <h2>{viewingCategory.name}</h2>
                <p>{categoryPageNotes.length} notes found</p>
              </div>
              <span>{notes.filter(n => n.category_id === viewingCategory.id).length} total notes</span>
            </div>

            {visibleCategoryNotes.length === 0 ? (
              <EmptyState
                title="No notes found"
                text="Try another search or create a note in this category."
                actionLabel="New note"
                onAction={() => openCreate(viewingCategory.id)}
              />
            ) : (
              <div className="note-list">
                {visibleCategoryNotes.map(note => (
                  <article
                    className="note-row clickable"
                    key={note.id}
                    role="button"
                    tabIndex={0}
                    title="Open note"
                    onClick={() => openReader(note)}
                    onKeyDown={e => readerKeyDown(e, note)}
                  >
                    <div className="note-icon"><FileText size={20} /></div>
                    <div className="note-main">
                      <div className="note-title-line">
                        <h3>{note.title}</h3>
                        <span className="category-pill">{categoryName(note.category_id)}</span>
                      </div>
                      <p className="note-content">{previewText(note.content) || "No content added."}</p>
                      <small>Note #{note.id} · {new Date(note.created_at).toLocaleString()}</small>
                    </div>
                    <div className="note-actions" onClick={e => e.stopPropagation()}>
                      <button className="icon-button" title="Edit note" onClick={() => openEdit(note)}>
                        <Pencil size={16} />
                      </button>
                      <button className="icon-button danger-icon" title="Move to trash" onClick={() => removeNote(note.id)}>
                        <Trash2 size={16} />
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            )}

            <div className="pagination">
              <span>Page {currentPage} of {categoryTotalPages}</span>
              <div>
                <button className="secondary" disabled={currentPage <= 1} onClick={() => setCurrentPage(p => p - 1)}>
                  <ChevronLeft size={16} /> Previous
                </button>
                <button className="secondary" disabled={currentPage >= categoryTotalPages} onClick={() => setCurrentPage(p => p + 1)}>
                  Next <ChevronRight size={16} />
                </button>
              </div>
            </div>
          </>
        )}

        {page === "Trash" && (
          <>
            <div className="section-summary">
              <div><h2>Trash</h2><p>Restore notes or permanently delete them.</p></div>
              <span>{notes.length} deleted notes</span>
            </div>

            {notes.length === 0 ? (
              <EmptyState title="Trash is empty" text="Notes you move to Trash will appear here." />
            ) : (
              <div className="note-list">
                {notes.map(note => (
                  <article
                    className="note-row clickable"
                    key={note.id}
                    role="button"
                    tabIndex={0}
                    title="Open note"
                    onClick={() => openReader(note, true)}
                    onKeyDown={e => readerKeyDown(e, note, true)}
                  >
                    <div className="note-icon trash-note-icon"><Trash2 size={20} /></div>
                    <div className="note-main">
                      <h3>{note.title}</h3>
                      <p className="note-content">{previewText(note.content) || "No content added."}</p>
                      <small>Note #{note.id}</small>
                    </div>
                    <div className="note-actions" onClick={e => e.stopPropagation()}>
                      <button className="secondary" onClick={() => restore(note.id)}>
                        <RotateCcw size={15} /> Restore
                      </button>
                      <button className="icon-button danger-icon" title="Delete permanently" onClick={() => permanentDelete(note.id)}>
                        <Trash size={16} />
                      </button>
                    </div>
                  </article>
                ))}
              </div>
            )}
          </>
        )}

        {page === "Users" && me.role === "admin" && (
          <>
            <div className="section-summary">
              <div><h2>Users</h2><p>Accounts registered in NoteFlow</p></div>
              <span>{users.length} users</span>
            </div>

            <div className="user-table">
              <div className="user-table-head">
                <span>User</span><span>Role</span><span>Notes</span>
                <span className="col-account-id">Account ID</span><span>Actions</span>
              </div>
              {users.map(user => (
                <div className="user-table-row" key={user.id}>
                  <div className="user-cell">
                    <div className="user-avatar">{user.username.slice(0, 1).toUpperCase()}</div>
                    <b>{user.username}</b>
                  </div>
                  <span className="role-pill">{user.role}</span>
                  <span>{user.notes_count}</span>
                  <small>#{user.id}</small>
                  <div className="user-table-actions">
                    <button className="icon-button" title="Edit user" onClick={() => openEditUser(user)}>
                      <Pencil size={16} />
                    </button>
                    <button
                      className="icon-button danger-icon"
                      title={user.id === me.id ? "You cannot delete your own account" : "Delete user"}
                      disabled={user.id === me.id}
                      onClick={() => deleteUser(user)}
                    >
                      <Trash2 size={16} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </>
        )}

        {page === "Analytics" && stats && (
          <>
            <div className="stats">
              <Stat title="Total notes" value={stats.total_notes} icon={Files} />
              <Stat title="Created today" value={stats.created_today} icon={Plus} />
              <Stat title="Categories" value={cats.length} icon={Folder} />
              <Stat title="Trash" value={stats.trash_count} icon={Trash2} />
              <Stat title="Trash rate" value={`${trashRate}%`} icon={Percent} />
            </div>

            <div className="charts">
              <Chart
                title="Activity over time"
                subtitle={`Notes created, by ${activityPeriod === "daily" ? "day" : activityPeriod === "weekly" ? "week" : "month"}`}
                actions={
                  <SegmentedControl
                    value={activityPeriod}
                    onChange={setActivityPeriod}
                    options={activityPeriods}
                  />
                }
              >
                <ResponsiveContainer>
                  <BarChart data={activityByPeriod[activityPeriod].data} margin={{ top: 6, right: 8, left: -4, bottom: 0 }}>
                    <CartesianGrid stroke={gridStroke} vertical={false} />
                    <XAxis dataKey={activityByPeriod[activityPeriod].key} tick={axisTick} axisLine={{ stroke: gridStroke }} tickLine={false} />
                    <YAxis allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} width={38} />
                    <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgba(139, 92, 246, .08)" }} />
                    <Bar dataKey="count" name="Notes" fill="#8b5cf6" radius={[6, 6, 0, 0]} maxBarSize={28} />
                  </BarChart>
                </ResponsiveContainer>
              </Chart>

              <Chart title="Category distribution" subtitle="Active notes by category">
                <ResponsiveContainer>
                  {categoryChart.mode === "pie" ? (
                    <PieChart margin={PIE_MARGIN}>
                      <Pie
                        data={categoryChart.data}
                        dataKey="count"
                        nameKey="category"
                        innerRadius="36%"
                        outerRadius="60%"
                        paddingAngle={2}
                        cornerRadius={4}
                        label={makePieLabel(categoryChart.data.map(item => Number(item.count)), 2)}
                        labelLine={false}
                      >
                        {categoryChart.data.map((x, i) => (
                          <Cell key={i} fill={colors[i % colors.length]} stroke="#ffffff" strokeWidth={2} />
                        ))}
                      </Pie>
                      <Tooltip content={<ChartTooltip />} />
                      <Legend content={renderChartLegend} />
                    </PieChart>
                  ) : (
                    <BarChart data={categoryChart.data} layout="vertical" margin={{ top: 6, right: 16, left: 0, bottom: 0 }}>
                      <CartesianGrid stroke={gridStroke} horizontal={false} />
                      <XAxis type="number" allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} />
                      <YAxis dataKey="category" type="category" width={92} tick={axisTick} axisLine={false} tickLine={false} />
                      <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgba(139, 92, 246, .08)" }} />
                      <Bar dataKey="count" name="Notes" fill="#8b5cf6" radius={[0, 6, 6, 0]} maxBarSize={22} />
                    </BarChart>
                  )}
                </ResponsiveContainer>
              </Chart>

              <Chart title="Notes growth" subtitle="Cumulative total, last 12 months">
                <ResponsiveContainer>
                  <AreaChart data={stats.cumulative_activity} margin={{ top: 6, right: 8, left: -4, bottom: 0 }}>
                    <defs>
                      <linearGradient id="growthFill" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stopColor="#10b981" stopOpacity={0.28} />
                        <stop offset="100%" stopColor="#10b981" stopOpacity={0} />
                      </linearGradient>
                    </defs>
                    <CartesianGrid stroke={gridStroke} vertical={false} />
                    <XAxis dataKey="month" tick={axisTick} axisLine={{ stroke: gridStroke }} tickLine={false} />
                    <YAxis allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} width={38} />
                    <Tooltip content={<ChartTooltip />} cursor={{ stroke: "#10b981", strokeWidth: 1, strokeDasharray: "3 3" }} />
                    <Area
                      type="monotone"
                      dataKey="total"
                      name="Total notes"
                      stroke="#10b981"
                      strokeWidth={2.5}
                      fill="url(#growthFill)"
                      dot={{ r: 4, fill: "#10b981", stroke: "#fff", strokeWidth: 2 }}
                      activeDot={{ r: 6, fill: "#10b981", stroke: "#fff", strokeWidth: 2 }}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </Chart>

              <Chart title="Most active days" subtitle="Last 90 days, by weekday">
                <ResponsiveContainer>
                  <BarChart data={stats.weekday_activity} margin={{ top: 6, right: 8, left: -4, bottom: 0 }}>
                    <CartesianGrid stroke={gridStroke} vertical={false} />
                    <XAxis dataKey="day" tick={axisTick} axisLine={{ stroke: gridStroke }} tickLine={false} />
                    <YAxis allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} width={38} />
                    <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgba(249, 115, 22, .08)" }} />
                    <Bar dataKey="count" name="Notes" fill="#f97316" radius={[6, 6, 0, 0]} maxBarSize={28} />
                  </BarChart>
                </ResponsiveContainer>
              </Chart>

              {me.role === "admin" && (
                <Chart title="User activity" subtitle="Active vs. trashed, top accounts">
                  <ResponsiveContainer>
                    <BarChart data={userChart} layout="vertical" margin={{ top: 6, right: 16, left: 0, bottom: 0 }}>
                      <CartesianGrid stroke={gridStroke} horizontal={false} />
                      <XAxis type="number" allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} />
                      <YAxis dataKey="username" type="category" width={92} tick={axisTick} axisLine={false} tickLine={false} />
                      <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgba(6, 182, 212, .08)" }} />
                      <Legend content={renderChartLegend} />
                      <Bar dataKey="count" name="Active" stackId="a" fill="#06b6d4" maxBarSize={22} />
                      <Bar dataKey="trash_count" name="Trash" stackId="a" fill="#f59e0b" radius={[0, 6, 6, 0]} maxBarSize={22} />
                    </BarChart>
                  </ResponsiveContainer>
                </Chart>
              )}
            </div>

            {me.role === "admin" && stats.user_activity.length > 0 && (
              <>
                <div className="section-summary">
                  <div><h2>User breakdown</h2><p>Active and trashed notes per account.</p></div>
                  <span>{stats.user_activity.length} users</span>
                </div>

                <div className="analytics-table">
                  <div className="analytics-table-head">
                    <span>User</span><span>Active notes</span><span>Trash</span><span>Total</span>
                  </div>
                  {stats.user_activity.map(u => (
                    <div className="analytics-table-row" key={u.username}>
                      <span>{u.username}</span>
                      <span>{u.count}</span>
                      <span>{u.trash_count}</span>
                      <span>{u.count + u.trash_count}</span>
                    </div>
                  ))}
                </div>
              </>
            )}
          </>
        )}

        {page === "Chart Studio" && (
          <>
            <div className="studio-intro">
              <div className="studio-icon"><ChartColumnIncreasing size={25} /></div>
              <div><h2>Create a custom chart</h2><p>Choose a data source and chart style, then save it to your personal chart collection.</p></div>
            </div>

            <form className="studio-form" onSubmit={chartForm.handleSubmit(saveChart)} noValidate>
              <label>Chart name</label>
              <input
                placeholder="Example: Monthly note activity"
                {...chartForm.register("name", { required: "Chart name is required" })}
              />
              {chartForm.formState.errors.name && (
                <small className="error">{chartForm.formState.errors.name.message}</small>
              )}

              <div className="studio-fields">
                <div>
                  <label>Data source</label>
                  <Controller
                    name="metric"
                    control={chartForm.control}
                    render={({ field }) => (
                      <Select
                        value={field.value}
                        onChange={field.onChange}
                        options={[
                          { value: "daily_activity", label: "Daily activity" },
                          { value: "weekly_activity", label: "Weekly activity" },
                          { value: "monthly_activity", label: "Monthly activity" },
                          { value: "weekday_activity", label: "Activity by weekday" },
                          { value: "cumulative_activity", label: "Notes growth (cumulative)" },
                          { value: "category_distribution", label: "Category distribution" },
                          ...(me.role === "admin" ? [{ value: "user_activity", label: "User activity" }] : [])
                        ]}
                      />
                    )}
                  />
                </div>
                <div>
                  <label>Chart type</label>
                  <Controller
                    name="type"
                    control={chartForm.control}
                    render={({ field }) => (
                      <Select
                        value={field.value}
                        onChange={field.onChange}
                        options={[
                          { value: "bar", label: "Bar chart" },
                          { value: "line", label: "Line chart" },
                          { value: "pie", label: "Pie chart" }
                        ]}
                      />
                    )}
                  />
                </div>
              </div>

              <div className="studio-preview">
                <h3>Preview</h3>
                <CustomChart metric={chartMetric} type={chartType} data={chartData(chartMetric)} />
              </div>

              <button className="primary"><Save size={16} /> Save chart</button>
            </form>

            <div className="section-summary">
              <div><h2>Saved charts</h2><p>Your saved chart configurations</p></div>
              <span>{savedCharts.length} charts</span>
            </div>

            {savedCharts.length === 0 ? (
              <EmptyState title="No saved charts yet" text="Create and save your first chart above." />
            ) : (
              <div className="saved-chart-grid">
                {savedCharts.map(chart => (
                  <article className="saved-chart-card" key={chart.id}>
                    <div className="saved-chart-heading">
                      <div><h3>{chart.name}</h3><small>{chart.metric.replaceAll("_", " ")} · {chart.type} chart</small></div>
                      <button className="icon-button danger-icon" onClick={() => deleteChart(chart.id)} title="Remove chart"><Trash size={16} /></button>
                    </div>
                    <CustomChart metric={chart.metric} type={chart.type} data={chartData(chart.metric)} />
                  </article>
                ))}
              </div>
            )}
          </>
        )}
      </main>
    </div>
    <ToastStack toasts={toasts} onDismiss={dismissToast} />
    </>
  );
}

function Stat({ title, value, icon: Icon }) {
  return (
    <div className="stat">
      <div className="stat-icon"><Icon size={18} /></div>
      <small>{title}</small>
      <strong>{value ?? 0}</strong>
    </div>
  );
}

function Chart({ title, subtitle, actions, children }) {
  return (
    <div className="chart">
      <div className="chart-head">
        <div>
          <h3>{title}</h3>
          {subtitle && <small className="chart-subtitle">{subtitle}</small>}
        </div>
        {actions}
      </div>
      <div className="chart-body">{children}</div>
    </div>
  );
}

function SegmentedControl({ value, onChange, options }) {
  return (
    <div className="segmented">
      {options.map(opt => (
        <button
          key={opt.value}
          type="button"
          className={`segmented-option ${value === opt.value ? "active" : ""}`}
          onClick={() => onChange(opt.value)}
        >
          {opt.label}
        </button>
      ))}
    </div>
  );
}

function ChartTooltip({ active, payload, label }) {
  if (!active || !payload?.length) return null;

  return (
    <div className="chart-tooltip">
      {(label !== undefined && label !== null) && (
        <div className="chart-tooltip-label">{label}</div>
      )}
      {payload.map((p, i) => (
        <div className="chart-tooltip-row" key={i}>
          <span className="chart-tooltip-key" style={{ background: p.color || p.fill }} />
          <span className="chart-tooltip-name">{p.name}</span>
          <strong className="chart-tooltip-value">
            {typeof p.value === "number" ? p.value.toLocaleString() : p.value}
          </strong>
        </div>
      ))}
    </div>
  );
}

function renderChartLegend({ payload }) {
  if (!payload?.length) return null;

  return (
    <div className="chart-legend">
      {payload.map((entry, i) => (
        <span className="chart-legend-item" key={i}>
          <span className="chart-legend-swatch" style={{ background: entry.color }} />
          {entry.value}
        </span>
      ))}
    </div>
  );
}

function CustomChart({ metric, type, data }) {
  const isCategory = metric === "category_distribution";
  const isUser = metric === "user_activity";
  const xKey =
    isCategory ? "category" :
    isUser ? "username" :
    metric === "monthly_activity" ? "month" :
    metric === "weekly_activity" ? "week" :
    metric === "weekday_activity" ? "day" :
    metric === "cumulative_activity" ? "month" :
    "date";
  const yKey = metric === "cumulative_activity" ? "total" : "count";

  // A pie can't show a 0 value, and its label would only add clutter.
  const pieData = type === "pie" ? (data || []).filter(item => Number(item[yKey]) > 0) : data;

  if (!pieData?.length) return <div className="chart-empty">No data available for this chart yet.</div>;

  if (type === "pie") {
    const total = pieData.reduce((sum, item) => sum + Number(item[yKey]), 0);
    const many = pieData.length > PIE_MANY_SLICES;
    const labelled = pieData.length <= PIE_LABEL_MAX_SLICES;
    return (
      <div className="pie-layout">
        <div className="custom-chart custom-chart-pie">
          <ResponsiveContainer width="100%" height="100%">
            <PieChart margin={PIE_MARGIN}>
              <Pie
                data={pieData}
                dataKey={yKey}
                nameKey={xKey}
                innerRadius={labelled ? "36%" : "50%"}
                outerRadius={labelled ? "60%" : "82%"}
                paddingAngle={many ? 0.5 : 2}
                cornerRadius={4}
                label={labelled ? makePieLabel(pieData.map(item => Number(item[yKey])), many ? 0.5 : 2) : false}
                labelLine={false}
              >
                {pieData.map((item, i) => (
                  <Cell key={i} fill={colors[i % colors.length]} stroke="#ffffff" strokeWidth={many ? 1 : 2} />
                ))}
              </Pie>
              <Tooltip content={<ChartTooltip />} />
            </PieChart>
          </ResponsiveContainer>
        </div>
        {/* Every slice with its value and share, so small slices are readable too. */}
        <ul className="pie-legend">
          {pieData.map((item, i) => {
            const share = (Number(item[yKey]) / total) * 100;
            return (
              <li key={i}>
                <span className="chart-legend-swatch" style={{ background: colors[i % colors.length] }} />
                <span className="pie-legend-name">{item[xKey]}</span>
                <span className="pie-legend-value">
                  {item[yKey]} <small>({share < 1 ? "<1" : Math.round(share)}%)</small>
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    );
  }

  return (
    <div className="custom-chart">
      <ResponsiveContainer width="100%" height="100%">
        {type === "line" ? (
          <LineChart data={data} margin={{ top: 6, right: 8, left: -4, bottom: 0 }}>
            <CartesianGrid stroke={gridStroke} vertical={false} />
            <XAxis dataKey={xKey} tick={axisTick} axisLine={{ stroke: gridStroke }} tickLine={false} />
            <YAxis allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} width={38} />
            <Tooltip content={<ChartTooltip />} cursor={{ stroke: "#8b5cf6", strokeWidth: 1, strokeDasharray: "3 3" }} />
            <Line
              dataKey={yKey}
              name="Value"
              stroke="#8b5cf6"
              strokeWidth={2.5}
              dot={{ r: 4, fill: "#8b5cf6", stroke: "#fff", strokeWidth: 2 }}
              activeDot={{ r: 6 }}
            />
          </LineChart>
        ) : (
          <BarChart data={data} margin={{ top: 6, right: 8, left: -4, bottom: 0 }}>
            <CartesianGrid stroke={gridStroke} vertical={false} />
            <XAxis dataKey={xKey} tick={axisTick} axisLine={{ stroke: gridStroke }} tickLine={false} />
            <YAxis allowDecimals={false} tick={axisTick} axisLine={false} tickLine={false} width={38} />
            <Tooltip content={<ChartTooltip />} cursor={{ fill: "rgba(139, 92, 246, .08)" }} />
            <Bar dataKey={yKey} name="Value" fill="#8b5cf6" radius={[6, 6, 0, 0]} maxBarSize={28} />
          </BarChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}

function EmptyState({ title, text, actionLabel, onAction }) {
  return (
    <div className="empty-state">
      <div><FileText size={25} /></div>
      <h3>{title}</h3>
      <p>{text}</p>
      {actionLabel && onAction && (
        <button className="primary" onClick={onAction}>
          <Plus size={16} /> {actionLabel}
        </button>
      )}
    </div>
  );
}

function Select({ value, onChange, options, placeholder = "Select..." }) {
  const [open, setOpen] = useState(false);
  const [menuPos, setMenuPos] = useState(null);
  const rootRef = useRef(null);
  const menuRef = useRef(null);

  function updatePosition() {
    const el = rootRef.current;
    if (!el) return;

    const rect = el.getBoundingClientRect();
    const estimatedHeight = 260;
    const spaceBelow = window.innerHeight - rect.bottom;
    const openUpward = spaceBelow < estimatedHeight + 12 && rect.top > spaceBelow;

    setMenuPos({
      left: rect.left,
      width: rect.width,
      top: openUpward ? rect.top - 6 : rect.bottom + 6,
      placement: openUpward ? "top" : "bottom"
    });
  }

  useEffect(() => {
    if (!open) return;

    updatePosition();

    function onPointerDown(e) {
      if (
        (rootRef.current && rootRef.current.contains(e.target)) ||
        (menuRef.current && menuRef.current.contains(e.target))
      ) return;
      setOpen(false);
    }

    function onKeyDown(e) {
      if (e.key !== "Escape") return;
      e.stopPropagation();
      setOpen(false);
    }

    function onReposition() {
      updatePosition();
    }

    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("scroll", onReposition, true);
    window.addEventListener("resize", onReposition);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("scroll", onReposition, true);
      window.removeEventListener("resize", onReposition);
    };
  }, [open]);

  const current = options.find(o => String(o.value) === String(value));

  return (
    <div className="select" ref={rootRef}>
      <button
        type="button"
        className={`select-trigger ${open ? "open" : ""}`}
        onClick={() => setOpen(o => !o)}
      >
        <span className={current ? "" : "select-placeholder"}>
          {current ? current.label : placeholder}
        </span>
        <ChevronDown size={16} />
      </button>

      {open && menuPos && createPortal(
        <div
          className={`select-menu placement-${menuPos.placement}`}
          ref={menuRef}
          style={{
            top: menuPos.top,
            left: menuPos.left,
            width: menuPos.width,
            transform: menuPos.placement === "top" ? "translateY(-100%)" : undefined
          }}
        >
          {options.map(opt => {
            const selected = String(opt.value) === String(value);
            return (
              <button
                type="button"
                key={opt.value}
                className={`select-option ${selected ? "selected" : ""}`}
                onClick={() => {
                  onChange(opt.value);
                  setOpen(false);
                }}
              >
                {opt.label}
                {selected && <Check size={14} />}
              </button>
            );
          })}
        </div>,
        document.body
      )}
    </div>
  );
}

function ConfirmDialog({ title, message, confirmLabel, danger, busy, onConfirm, onCancel }) {
  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="confirm-modal" onClick={e => e.stopPropagation()}>
        <div className={`confirm-icon${danger ? " danger" : ""}`}>
          <AlertTriangle size={22} />
        </div>
        <h2>{title}</h2>
        <p>{message}</p>
        <div className="modal-actions">
          <button type="button" className="secondary" disabled={busy} onClick={onCancel}>
            Cancel
          </button>
          <button
            type="button"
            className={danger ? "danger-button" : "primary"}
            disabled={busy}
            onClick={onConfirm}
          >
            {busy ? "Please wait…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

function ToastStack({ toasts, onDismiss }) {
  if (!toasts.length) return null;

  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map(toast => (
        <div className={`toast toast-${toast.type}`} key={toast.id}>
          <div className="toast-icon">
            {toast.type === "error" ? <XCircle size={18} /> : <CheckCircle2 size={18} />}
          </div>
          <p>{toast.text}</p>
          <button
            type="button"
            className="toast-close"
            aria-label="Dismiss notification"
            onClick={() => onDismiss(toast.id)}
          >
            <X size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}

function Modal({ title, onClose, children, className = "" }) {
  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className={`editor-modal ${className}`} onClick={e => e.stopPropagation()}>
        <div className="modal-heading">
          <h2>{title}</h2>
          <button type="button" className="icon-button" onClick={onClose}>
            <X size={19} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

// ---------- Read-only note rendering ----------
// Turns plain note text into readable blocks without any HTML injection:
// "Label:" lines become headings, "- " / "1. " runs become lists, sections
// labelled Example / Commands / Config become code blocks, and inline labels
// like "Q:", "A:" or "Watch out:" are bolded.

const BULLET = /^\s*[-*•]\s+/;
const NUMBERED = /^\s*\d+[.)]\s+/;
const HEADING = /^[A-Za-z][^:]{2,40}:$/;
const CODE_HEADING = /example|command|config/i;
const INLINE_LABEL = /^((?:Q|A|Tip|Remember|Watch out|Problem seen|Common problem|Note)):\s?(.*)$/;

function withLabel(line) {
  const match = line.match(INLINE_LABEL);
  if (!match) return line;
  return <><strong>{match[1]}:</strong>{match[2] ? ` ${match[2]}` : ""}</>;
}

function renderLines(lines) {
  const out = [];
  let i = 0;
  while (i < lines.length) {
    if (BULLET.test(lines[i])) {
      const items = [];
      while (i < lines.length && BULLET.test(lines[i])) items.push(lines[i++].replace(BULLET, ""));
      out.push(<ul key={out.length}>{items.map((t, j) => <li key={j}>{t}</li>)}</ul>);
    } else if (NUMBERED.test(lines[i])) {
      const items = [];
      while (i < lines.length && NUMBERED.test(lines[i])) items.push(lines[i++].replace(NUMBERED, ""));
      out.push(<ol key={out.length}>{items.map((t, j) => <li key={j}>{t}</li>)}</ol>);
    } else {
      const para = [];
      while (i < lines.length && !BULLET.test(lines[i]) && !NUMBERED.test(lines[i])) para.push(lines[i++]);
      out.push(
        <p key={out.length}>
          {para.map((line, j) => <React.Fragment key={j}>{j > 0 && <br />}{withLabel(line)}</React.Fragment>)}
        </p>
      );
    }
  }
  return out;
}

function NoteBody({ text }) {
  const blocks = (text || "")
    .replace(/\r\n/g, "\n")
    .split(/\n\s*\n/)
    .map(b => b.replace(/^\n+|\s+$/g, ""))
    .filter(Boolean);

  if (blocks.length === 0) return <p className="note-reader-empty">No content added.</p>;

  return (
    <div className="note-reader-body">
      {blocks.map((block, i) => {
        let lines = block.split("\n");
        let heading = null;
        if (lines.length > 1 && HEADING.test(lines[0].trim())) {
          heading = lines[0].trim().slice(0, -1);
          lines = lines.slice(1);
        }
        const isCode = heading && CODE_HEADING.test(heading);
        return (
          <section className="note-block" key={i}>
            {heading && <h4>{heading}</h4>}
            {isCode
              ? <pre className="note-code"><code>{lines.join("\n")}</code></pre>
              : renderLines(lines)}
          </section>
        );
      })}
    </div>
  );
}

export default App;
