import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { AppContext } from "./appContext";
import {
  clearAuthToken,
  fetchAccountWorkspace,
  fetchCurrentUser,
  getAuthToken,
  loginUser,
  saveAccountWorkspace,
  setAuthToken,
  signupPatient,
} from "../services/api";
import { mockResponses } from "../data/mockResponses";

const INITIAL_VAULT = {
  age: "",
  gender: "",
  governorate: "",
  chronicConditions: [],
  allergies: "",
  medications: [],
  latitude: null,
  longitude: null,
};

const INITIAL_GUEST_AUTH = {
  mode: "guest",
  role: "guest",
  name: "زائر (وضع الضيف)",
  email: "",
  id: null,
};

function createEmptySession(index = 1) {
  return {
    id: "sess-" + crypto.randomUUID().slice(0, 10),
    title: `${"جلسة فرز #" + index}`,
    titleIsCustom: false,
    createdAt: new Date().toISOString(),
    messages: [],
  };
}

function toPatientVault(user, workspaceProfile = {}) {
  return {
    ...INITIAL_VAULT,
    age: (workspaceProfile?.age ?? user?.age) == null
      ? ""
      : String(workspaceProfile?.age ?? user?.age),
    gender: (workspaceProfile?.gender ?? user?.gender) === "male"
      ? "ذكر"
      : (workspaceProfile?.gender ?? user?.gender) === "female"
        ? "أنثى"
        : "",
    chronicConditions: Array.isArray(workspaceProfile?.chronic_conditions)
      ? workspaceProfile.chronic_conditions
      : Array.isArray(user?.chronic_conditions)
        ? user.chronic_conditions
      : [],
    allergies: Array.isArray(workspaceProfile?.allergies)
      ? workspaceProfile.allergies.join("، ")
      : Array.isArray(user?.allergies)
        ? user.allergies.join("، ")
        : "",
    medications: Array.isArray(workspaceProfile?.medications)
      ? workspaceProfile.medications
      : [],
    governorate: workspaceProfile?.governorate || "",
  };
}

function readValidatedTokenRole() {
  try {
    const token = getAuthToken();
    const payloadPart = token.split(".")[1];
    if (!payloadPart) return null;
    const base64 = payloadPart.replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, "=");
    const payload = JSON.parse(window.atob(padded));
    return payload.role === "admin" ? "admin" : payload.role === "patient" ? "patient" : null;
  } catch {
    return null;
  }
}

function normalizeArabicDigits(value) {
  return String(value || "").replace(/[\u0660-\u0669\u06F0-\u06F9]/g, (ch) => {
    const code = ch.charCodeAt(0);
    if (code >= 0x0660 && code <= 0x0669) return String(code - 0x0660);
    return String(code - 0x06f0);
  });
}

function toAuthUser(user, role) {
  return {
    mode: role === "admin" ? "admin" : "personal",
    role,
    id: user?.id ?? null,
    name: user?.name || user?.email || "مستخدم",
    email: user?.email || "",
  };
}

function splitProfileList(value) {
  if (Array.isArray(value)) return value;
  return String(value || "")
    .split(/[،,]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function getPatientProfilePayload(patientVault) {
  const normalizedAge = normalizeArabicDigits(patientVault.age);
  const ageValue = Number.parseInt(normalizedAge.match(/\d+/)?.[0] || "", 10);
  const validAge =
    Number.isInteger(ageValue) && ageValue >= 0 && ageValue <= 130 ? ageValue : null;
  const gender =
    patientVault.gender === "ذكر" || patientVault.gender === "male"
      ? "male"
      : patientVault.gender === "أنثى" || patientVault.gender === "female"
        ? "female"
        : null;
  const hasCoords =
    typeof patientVault.latitude === "number" &&
    typeof patientVault.longitude === "number";
  const profile = {
    age: validAge,
    gender,
    chronic_conditions: splitProfileList(patientVault.chronicConditions),
    allergies: splitProfileList(patientVault.allergies),
    medications: splitProfileList(patientVault.medications),
    governorate: patientVault.governorate || "",
    ...(hasCoords
      ? { latitude: patientVault.latitude, longitude: patientVault.longitude }
      : {}),
  };
  const hasData =
    profile.age !== null ||
    profile.gender ||
    profile.chronic_conditions.length ||
    profile.allergies.length ||
    profile.medications.length ||
    profile.governorate ||
    hasCoords;
  return hasData ? profile : null;
}

const USER_HISTORY_STORAGE_PREFIX = "shefaguide_user_history_v1:";
const GUEST_WORKSPACE_STORAGE_KEY = "shefaguide_guest_workspace_v1";
const ACTIVE_SESSION_STORAGE_PREFIX = "shefaguide_active_session_v1:";
const AUTH_USER_STORAGE_KEY = "shefaguide_auth_user_v1";

function readStoredAuthUser() {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(AUTH_USER_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || !parsed.role) return null;
    return parsed;
  } catch {
    return null;
  }
}

function writeStoredAuthUser(user) {
  if (typeof window === "undefined") return;
  try {
    if (user) {
      window.localStorage.setItem(AUTH_USER_STORAGE_KEY, JSON.stringify(user));
    } else {
      window.localStorage.removeItem(AUTH_USER_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

function isTransientAuthError(error) {
  const status = error?.status;
  if (status === 401 || status === 403) return false;
  return !status || status >= 500 || status === 408 || status === 429;
}

function delayMs(ms) {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms);
  });
}

function readUrlSessionId() {
  if (typeof window === "undefined") return null;
  try {
    const value = new URLSearchParams(window.location.search).get("session");
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

function readStoredActiveSessionId(scopeKey) {
  if (typeof window === "undefined" || !scopeKey) return null;
  try {
    const value = window.localStorage.getItem(
      `${ACTIVE_SESSION_STORAGE_PREFIX}${scopeKey}`
    );
    return value && value.trim() ? value.trim() : null;
  } catch {
    return null;
  }
}

function writeStoredActiveSessionId(scopeKey, sessionId) {
  if (typeof window === "undefined" || !scopeKey) return;
  try {
    const key = `${ACTIVE_SESSION_STORAGE_PREFIX}${scopeKey}`;
    if (sessionId) window.localStorage.setItem(key, sessionId);
    else window.localStorage.removeItem(key);
  } catch {
    // ignore storage errors
  }
}

function resolveValidActiveSessionId(sessionsList, ...candidates) {
  if (!Array.isArray(sessionsList) || sessionsList.length === 0) return null;
  for (const candidate of candidates) {
    if (
      typeof candidate === "string" &&
      candidate &&
      sessionsList.some((session) => session.id === candidate)
    ) {
      return candidate;
    }
  }
  return sessionsList[0]?.id || null;
}

function getUserHistoryStorageKey(user) {
  const identifier = user?.id || user?.email;
  return identifier ? `${USER_HISTORY_STORAGE_PREFIX}${String(identifier).toLowerCase()}` : null;
}

function readUserHistoryFromStorage(user) {
  if (typeof window === "undefined") return null;
  const key = getUserHistoryStorageKey(user);
  if (!key) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const sessions = Array.isArray(parsed?.sessions) && parsed.sessions.length > 0 ? parsed.sessions : null;
    const savedPasses = Array.isArray(parsed?.savedPasses) ? parsed.savedPasses : [];
    const activeSessionId = typeof parsed?.activeSessionId === "string" ? parsed.activeSessionId : null;
    return { sessions, savedPasses, activeSessionId };
  } catch {
    return null;
  }
}

function removeUserHistoryFromStorage(user) {
  if (typeof window === "undefined") return;
  const key = getUserHistoryStorageKey(user);
  if (!key) return;
  try {
    window.localStorage.removeItem(key);
  } catch {
    // ignore storage errors
  }
}

function readGuestWorkspace() {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(GUEST_WORKSPACE_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return {
      sessions: Array.isArray(parsed?.sessions) ? parsed.sessions : null,
      savedPasses: Array.isArray(parsed?.savedPasses) ? parsed.savedPasses : [],
      activeSessionId:
        typeof parsed?.activeSessionId === "string" ? parsed.activeSessionId : null,
      medicalProfile:
        parsed?.medicalProfile && typeof parsed.medicalProfile === "object"
          ? parsed.medicalProfile
          : {},
    };
  } catch {
    return null;
  }
}

function writeGuestWorkspace(payload) {
  if (typeof window === "undefined") return false;
  try {
    window.localStorage.setItem(GUEST_WORKSPACE_STORAGE_KEY, JSON.stringify(payload));
    return true;
  } catch {
    return false;
  }
}

export default function AppProvider({ children }) {
  const [theme, setTheme] = useState("light");
  const [authUser, setAuthUser] = useState(() =>
    getAuthToken() ? readStoredAuthUser() || INITIAL_GUEST_AUTH : INITIAL_GUEST_AUTH
  );
  const [authStatus, setAuthStatus] = useState("loading");
  const [patientVault, setPatientVault] = useState(INITIAL_VAULT);
  const [sessions, setSessions] = useState(() => [createEmptySession(1)]);
  const [activeSessionId, setActiveSessionId] = useState(null);
  const activeSession = useMemo(
    () =>
      sessions.find((session) => session.id === activeSessionId) ||
      sessions[0] ||
      null,
    [sessions, activeSessionId]
  );
  const currentSessionId = activeSession?.id || null;
  const [savedPasses, setSavedPasses] = useState([]);
  const [workspaceSyncStatus, setWorkspaceSyncStatus] = useState("idle");
  const [workspaceSyncError, setWorkspaceSyncError] = useState("");
  const workspaceSaveQueueRef = useRef(Promise.resolve());
  const pendingWorkspaceSaveRef = useRef(null);
  const [modalState, setModalState] = useState({
    isOpen: false,
    triageData: null,
    patientComplaint: "",
    patientContext: null,
    chatHistory: [],
  });

  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", theme === "dark");
  }, [theme]);

  useEffect(() => {
    if (authStatus === "guest") {
      const guestProfile = {
        ...patientVault,
        latitude: null,
        longitude: null,
      };
      const saved = writeGuestWorkspace({
        sessions,
        activeSessionId: currentSessionId,
        savedPasses,
        medicalProfile: guestProfile,
      });
      const timerId = window.setTimeout(() => {
        setWorkspaceSyncStatus(saved ? "saved" : "error");
        setWorkspaceSyncError(
          saved ? "" : "تعذر حفظ بيانات الضيف في تخزين هذا المتصفح."
        );
      }, 0);
      return () => window.clearTimeout(timerId);
    }

    if (authStatus !== "authenticated" || !authUser?.id) return undefined;
    const payload = {
      sessions,
      active_session_id: currentSessionId || null,
      saved_passes: savedPasses,
      medical_profile: (() => {
        const profile = getPatientProfilePayload(patientVault) || {};
        return {
          age: profile.age ?? null,
          gender: profile.gender ?? null,
          chronic_conditions: profile.chronic_conditions ?? [],
          allergies: profile.allergies ?? [],
          medications: profile.medications ?? [],
          governorate: profile.governorate ?? "",
        };
      })(),
    };
    const accessToken = getAuthToken();
    const scopeKey = `user:${authUser.id}`;
    writeStoredActiveSessionId(scopeKey, currentSessionId);
    pendingWorkspaceSaveRef.current = { payload, accessToken, authUser };
    const flushPendingSave = ({ keepalive = false } = {}) => {
      const pending = pendingWorkspaceSaveRef.current;
      if (!pending) return;
      pendingWorkspaceSaveRef.current = null;
      workspaceSaveQueueRef.current = workspaceSaveQueueRef.current
        .catch(() => undefined)
        .then(async () => {
          if (!keepalive) setWorkspaceSyncStatus("syncing");
          try {
            await saveAccountWorkspace(pending.payload, pending.accessToken, {
              keepalive,
            });
            removeUserHistoryFromStorage(pending.authUser);
            if (!keepalive) {
              setWorkspaceSyncStatus("saved");
              setWorkspaceSyncError("");
            }
          } catch (error) {
            if (!keepalive) {
              setWorkspaceSyncStatus("error");
              setWorkspaceSyncError(
                error?.message || "تعذرت مزامنة بيانات الحساب مع قاعدة البيانات."
              );
            }
          }
        });
    };

    const timeoutId = window.setTimeout(() => {
      flushPendingSave({ keepalive: false });
    }, 700);

    const handleVisibilityOrPageHide = () => {
      if (
        document.visibilityState === "hidden" ||
        pendingWorkspaceSaveRef.current
      ) {
        window.clearTimeout(timeoutId);
        flushPendingSave({ keepalive: true });
      }
    };

    window.addEventListener("pagehide", handleVisibilityOrPageHide);
    document.addEventListener("visibilitychange", handleVisibilityOrPageHide);
    return () => {
      window.clearTimeout(timeoutId);
      window.removeEventListener("pagehide", handleVisibilityOrPageHide);
      document.removeEventListener("visibilitychange", handleVisibilityOrPageHide);
    };
  }, [
    authStatus,
    authUser,
    sessions,
    currentSessionId,
    savedPasses,
    patientVault,
  ]);

  useEffect(() => {
    let cancelled = false;
    async function restoreSession() {
      const urlSessionId = readUrlSessionId();
      if (!getAuthToken()) {
        writeStoredAuthUser(null);
        const guestWorkspace = readGuestWorkspace();
        if (!cancelled) {
          const guestSessions = guestWorkspace?.sessions?.length
            ? guestWorkspace.sessions
            : [createEmptySession(1)];
          const resolvedGuestSessionId = resolveValidActiveSessionId(
            guestSessions,
            urlSessionId,
            readStoredActiveSessionId("guest"),
            guestWorkspace?.activeSessionId
          );
          setSessions(guestSessions);
          setActiveSessionId(resolvedGuestSessionId);
          writeStoredActiveSessionId("guest", resolvedGuestSessionId);
          setSavedPasses(guestWorkspace?.savedPasses || []);
          setPatientVault({
            ...INITIAL_VAULT,
            ...(guestWorkspace?.medicalProfile || {}),
          });
          setAuthStatus("guest");
        }
        return;
      }
      const retryDelays = [1000, 2500];
      let lastError = null;
      for (let attempt = 0; attempt <= retryDelays.length; attempt += 1) {
        try {
          const [user, accountWorkspace] = await Promise.all([
            fetchCurrentUser(),
            fetchAccountWorkspace(),
          ]);
          if (cancelled) return;
          const role = readValidatedTokenRole() || "patient";
          const nextAuthUser = toAuthUser(user, role);
          setAuthUser(nextAuthUser);
          writeStoredAuthUser(nextAuthUser);
          const scopeKey = `user:${nextAuthUser.id}`;
          const remoteSessions = Array.isArray(accountWorkspace?.sessions)
            ? accountWorkspace.sessions
            : [];
          const remotePasses = Array.isArray(accountWorkspace?.saved_passes)
            ? accountWorkspace.saved_passes
            : [];
          const legacyHistory =
            accountWorkspace?.workspace_initialized ||
            remoteSessions.length ||
            remotePasses.length
              ? null
              : readUserHistoryFromStorage(nextAuthUser);
          const restoredSessions =
            remoteSessions.length > 0
              ? remoteSessions
              : legacyHistory?.sessions || null;
          const restoredPasses =
            remotePasses.length > 0 || !legacyHistory
              ? remotePasses
              : legacyHistory.savedPasses;
          if (restoredSessions) {
            const resolvedId = resolveValidActiveSessionId(
              restoredSessions,
              urlSessionId,
              readStoredActiveSessionId(scopeKey),
              accountWorkspace?.active_session_id,
              legacyHistory?.activeSessionId
            );
            setSessions(restoredSessions);
            setActiveSessionId(resolvedId);
            writeStoredActiveSessionId(scopeKey, resolvedId);
          } else {
            const fresh = createEmptySession(1);
            setSessions([fresh]);
            setActiveSessionId(fresh.id);
            writeStoredActiveSessionId(scopeKey, fresh.id);
          }
          setSavedPasses(restoredPasses);
          const restoredVault = toPatientVault(user, accountWorkspace?.medical_profile);
          setPatientVault((prev) => ({
            ...restoredVault,
            latitude: prev.latitude ?? null,
            longitude: prev.longitude ?? null,
          }));
          setWorkspaceSyncStatus("saved");
          setWorkspaceSyncError("");
          setAuthStatus("authenticated");
          return;
        } catch (error) {
          if (cancelled) return;
          lastError = error;
          if (
            attempt < retryDelays.length &&
            isTransientAuthError(error)
          ) {
            await delayMs(retryDelays[attempt]);
            if (cancelled) return;
            continue;
          }
          break;
        }
      }
      if (cancelled) return;
      const error = lastError;
      setWorkspaceSyncStatus("error");
      setWorkspaceSyncError(
        error?.message || "تعذر تحميل بيانات الحساب من قاعدة البيانات."
      );
      if (error?.status === 401) {
        clearAuthToken();
        writeStoredAuthUser(null);
        setAuthUser(INITIAL_GUEST_AUTH);
        setPatientVault(INITIAL_VAULT);
        const guestWorkspace = readGuestWorkspace();
        const guestSessions = guestWorkspace?.sessions?.length
          ? guestWorkspace.sessions
          : [createEmptySession(1)];
        const resolvedGuestSessionId = resolveValidActiveSessionId(
          guestSessions,
          urlSessionId,
          readStoredActiveSessionId("guest"),
          guestWorkspace?.activeSessionId
        );
        setSessions(guestSessions);
        setActiveSessionId(resolvedGuestSessionId);
        writeStoredActiveSessionId("guest", resolvedGuestSessionId);
        setSavedPasses(guestWorkspace?.savedPasses || []);
        setPatientVault({
          ...INITIAL_VAULT,
          ...(guestWorkspace?.medicalProfile || {}),
        });
        setAuthStatus("guest");
      } else {
        const storedUser = readStoredAuthUser();
        const tokenRole = readValidatedTokenRole();
        if (storedUser) {
          setAuthUser(storedUser);
        } else if (tokenRole) {
          setAuthUser((prev) => ({
            ...prev,
            mode: tokenRole === "admin" ? "admin" : "personal",
            role: tokenRole,
          }));
        }
        setAuthStatus("unavailable");
        console.warn("Session restoration failed:", error?.message);
      }
    }
    restoreSession();
    return () => {
      cancelled = true;
    };
  }, []);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  const applyAuthResponse = useCallback(async (response) => {
    if (!response?.access_token || !response?.user || !response?.role) {
      throw new Error("استجابة المصادقة من الخادم غير مكتملة.");
    }
    setAuthToken(response.access_token);
    const nextAuthUser = toAuthUser(response.user, response.role);
    let accountWorkspace;
    try {
      accountWorkspace = await fetchAccountWorkspace();
    } catch (error) {
      clearAuthToken();
      throw error;
    }
    setAuthUser(nextAuthUser);
    writeStoredAuthUser(nextAuthUser);
    const remoteSessions = Array.isArray(accountWorkspace?.sessions)
      ? accountWorkspace.sessions
      : [];
    const remotePasses = Array.isArray(accountWorkspace?.saved_passes)
      ? accountWorkspace.saved_passes
      : [];
    const legacyHistory =
      accountWorkspace?.workspace_initialized ||
      remoteSessions.length ||
      remotePasses.length
        ? null
        : readUserHistoryFromStorage(nextAuthUser);
    const restoredSessions =
      remoteSessions.length > 0 ? remoteSessions : legacyHistory?.sessions || null;
    const scopeKey = `user:${nextAuthUser.id}`;
    if (restoredSessions) {
      const resolvedId = resolveValidActiveSessionId(
        restoredSessions,
        readStoredActiveSessionId(scopeKey),
        accountWorkspace?.active_session_id,
        legacyHistory?.activeSessionId
      );
      setSessions(restoredSessions);
      setActiveSessionId(resolvedId);
      writeStoredActiveSessionId(scopeKey, resolvedId);
    } else {
      const fresh = createEmptySession(1);
      setSessions([fresh]);
      setActiveSessionId(fresh.id);
      writeStoredActiveSessionId(scopeKey, fresh.id);
    }
    setSavedPasses(
      remotePasses.length || !legacyHistory ? remotePasses : legacyHistory.savedPasses
    );
    const nextVault = toPatientVault(response.user, accountWorkspace?.medical_profile);
    setPatientVault((prev) => ({
      ...nextVault,
      latitude: prev.latitude ?? null,
      longitude: prev.longitude ?? null,
    }));
    setWorkspaceSyncStatus("saved");
    setWorkspaceSyncError("");
    setAuthStatus("authenticated");
    return response;
  }, []);

  const login = useCallback(async ({ email, password, coords = null }) => {
    const response = await loginUser({ email, password });
    const applied = await applyAuthResponse(response);
    if (coords && typeof coords.latitude === "number" && typeof coords.longitude === "number") {
      setPatientVault((prev) => ({ ...prev, ...coords }));
    }
    return applied;
  }, [applyAuthResponse]);

  const signup = useCallback(async (payload) => {
    const response = await signupPatient(payload);
    if (response?.verification_required) {
      return response;
    }
    return applyAuthResponse(response);
  }, [applyAuthResponse]);

  const logout = useCallback(() => {
    pendingWorkspaceSaveRef.current = null;
    const guestWorkspace = readGuestWorkspace();
    clearAuthToken();
    writeStoredAuthUser(null);
    setAuthUser(INITIAL_GUEST_AUTH);
    setPatientVault({
      ...INITIAL_VAULT,
      ...(guestWorkspace?.medicalProfile || {}),
    });
    setAuthStatus("guest");
    const guestSessions = guestWorkspace?.sessions?.length
      ? guestWorkspace.sessions
      : [createEmptySession(1)];
    const resolvedGuestSessionId = resolveValidActiveSessionId(
      guestSessions,
      readStoredActiveSessionId("guest"),
      guestWorkspace?.activeSessionId
    );
    setSessions(guestSessions);
    setActiveSessionId(resolvedGuestSessionId);
    writeStoredActiveSessionId("guest", resolvedGuestSessionId);
    setSavedPasses(guestWorkspace?.savedPasses || []);
    setWorkspaceSyncStatus("saved");
    setWorkspaceSyncError("");
    setModalState({
      isOpen: false,
      triageData: null,
      patientComplaint: "",
      patientContext: null,
      chatHistory: [],
    });
  }, []);

  const continueAsGuest = useCallback(() => {
    logout();
  }, [logout]);

  const updatePatientVault = useCallback((patch) => {
    setPatientVault((prev) => ({ ...prev, ...patch }));
  }, []);

  const clearPatientVault = useCallback(() => {
    setPatientVault(INITIAL_VAULT);
    if (authStatus === "authenticated") {
      removeUserHistoryFromStorage(authUser);
      const fresh = createEmptySession(1);
      setSessions([fresh]);
      setActiveSessionId(fresh.id);
      setSavedPasses([]);
    }
  }, [authStatus, authUser]);

  const patientProfilePayload = useMemo(
    () => getPatientProfilePayload(patientVault),
    [patientVault]
  );

  const createNewSession = useCallback(() => {
    const next = createEmptySession(sessions.length + 1);
    setSessions((prev) => [next, ...prev]);
    setActiveSessionId(next.id);
    writeStoredActiveSessionId(
      authStatus === "authenticated" && authUser?.id ? `user:${authUser.id}` : "guest",
      next.id
    );
    return next.id;
  }, [sessions.length, authStatus, authUser]);

  const deleteSession = useCallback((sessionId) => {
    const remainingSessions = sessions.filter((session) => session.id !== sessionId);
    if (remainingSessions.length === sessions.length) {
      return { deleted: false, persisted: true };
    }

    const nextSessions = remainingSessions.length
      ? remainingSessions
      : [createEmptySession(1)];
    const nextActiveSessionId = nextSessions.some(
      (session) => session.id === currentSessionId
    )
      ? currentSessionId
      : nextSessions[0].id;
    const nextSavedPasses = savedPasses.filter(
      (pass) => pass.sessionId !== sessionId
    );

    setSessions(nextSessions);
    setActiveSessionId(nextActiveSessionId);
    writeStoredActiveSessionId(
      authStatus === "authenticated" && authUser?.id ? `user:${authUser.id}` : "guest",
      nextActiveSessionId
    );
    setSavedPasses(nextSavedPasses);

    return { deleted: true, persisted: true };
  }, [sessions, currentSessionId, savedPasses, authStatus, authUser]);

  const renameSession = useCallback((sessionId, rawTitle) => {
    const title = String(rawTitle || "").trim().slice(0, 60);
    if (!title) return { renamed: false, persisted: true };
    const existing = sessions.find((session) => session.id === sessionId);
    if (!existing) return { renamed: false, persisted: true };

    const nextSessions = sessions.map((session) =>
      session.id === sessionId
        ? { ...session, title, titleIsCustom: true }
        : session
    );
    setSessions(nextSessions);
    return { renamed: true, persisted: true };
  }, [sessions]);

  const selectSession = useCallback((sessionId) => {
    setActiveSessionId(sessionId);
    writeStoredActiveSessionId(
      authStatus === "authenticated" && authUser?.id ? `user:${authUser.id}` : "guest",
      sessionId
    );
  }, [authStatus, authUser]);

  const appendMessageToSession = useCallback((targetSessionId, messageObj, maybeTitle) => {
    setSessions((prev) =>
      prev.map((sess) => {
        if (sess.id !== targetSessionId) return sess;
        const updatedTitle =
          maybeTitle && sess.messages.length === 0 && !sess.titleIsCustom
            ? maybeTitle.slice(0, 38) + (maybeTitle.length > 38 ? "..." : "")
            : sess.title;
        return { ...sess, title: updatedTitle, messages: [...sess.messages, messageObj] };
      })
    );
  }, []);

  const updateMessageInSession = useCallback(
    (targetSessionId, messageId, patch, maybeTitle) => {
      setSessions((prev) =>
        prev.map((session) => {
          if (session.id !== targetSessionId) return session;
          const messageIndex = session.messages.findIndex(
            (message) => message.id === messageId
          );
          if (messageIndex === -1) return session;

          const messages = [...session.messages];
          messages[messageIndex] = { ...messages[messageIndex], ...patch };
          const updateTitle =
            maybeTitle &&
            messageIndex === 0 &&
            !session.titleIsCustom;
          const title = updateTitle
            ? maybeTitle.slice(0, 38) + (maybeTitle.length > 38 ? "..." : "")
            : session.title;
          return { ...session, title, messages };
        })
      );
    },
    []
  );

  const recordSavedPass = useCallback(({
    triageData,
    patientComplaint,
    chatHistory,
    sessionId,
    dedupeBySessionId = false,
  }) => {
    if (!triageData) return;
    const savedSessionId = sessionId || triageData.session_id || currentSessionId;
    const newPass = {
      passId: "pass-" + crypto.randomUUID().slice(0, 8),
      sessionId: savedSessionId,
      createdAt: new Date().toISOString(),
      patientComplaint: patientComplaint || "",
      triageData,
      patientVaultSnapshot: { ...patientVault },
      chatHistory: Array.isArray(chatHistory) ? chatHistory : activeSession?.messages || [],
    };
    setSavedPasses((prev) => {
      if (
        dedupeBySessionId &&
        savedSessionId &&
        prev.some(
          (pass) =>
            (pass.sessionId || pass.triageData?.session_id) === savedSessionId
        )
      ) {
        return prev;
      }
      return [newPass, ...prev];
    });
  }, [activeSession, currentSessionId, patientVault]);

  const clearSavedPasses = useCallback(() => setSavedPasses([]), []);

  const loadSamplePasses = useCallback(() => {
    if (authStatus !== "guest") return;

    const sampleComplaints = [
      "عندي كحة ناشفة مع حرارة خفيفة من يومين ومفيش ضيق نفس",
      "صداع نصفي من الصبح مع حساسية للضوء والغثيان خف شوية",
      "وجع أسنان حاد بيزيد مع البارد والسخن من إمبارح",
      "ألم خفيف في أسفل الظهر بعد شيل حاجة تقيلة ومفيش تنميل",
    ];
    const samples = mockResponses.map((resp, idx) => ({
      passId: `sample-pass-${idx + 1}`,
      sessionId: resp.session_id,
      createdAt: new Date(Date.now() - idx * 600000).toISOString(),
      patientComplaint: sampleComplaints[idx] || "شكوى استرشادية",
      triageData: resp,
      patientVaultSnapshot: { ...patientVault },
    }));
    setSavedPasses((prev) => {
      return prev.length === 0 ? samples : prev;
    });
  }, [authStatus, patientVault]);

  const removeSavedPass = useCallback((passId) => {
    setSavedPasses((prev) => prev.filter((pass) => pass.passId !== passId));
  }, []);

  const openDoctorPass = useCallback(
    (triageData, patientComplaint, customVaultSnapshot, customChatHistory) => {
      setModalState({
        isOpen: true,
        triageData,
        patientComplaint: patientComplaint || "",
        patientContext: customVaultSnapshot || patientVault,
        chatHistory: Array.isArray(customChatHistory)
          ? customChatHistory
          : activeSession?.messages || [],
      });
    },
    [activeSession, patientVault]
  );

  const closeDoctorPass = useCallback(() => {
    setModalState((prev) => ({ ...prev, isOpen: false }));
  }, []);

  const wipeAllMemory = useCallback(() => {
    logout();
  }, [logout]);

  const value = useMemo(() => ({
    theme,
    toggleTheme,
    authUser,
    authStatus,
    workspaceSyncStatus,
    workspaceSyncError,
    login,
    signup,
    applyAuthResponse,
    logout,
    continueAsGuest,
    patientVault,
    patientProfilePayload,
    updatePatientVault,
    clearPatientVault,
    sessions,
    activeSession,
    activeSessionId: currentSessionId,
    createNewSession,
    deleteSession,
    renameSession,
    selectSession,
    appendMessageToSession,
    updateMessageInSession,
    savedPasses,
    recordSavedPass,
    clearSavedPasses,
    loadSamplePasses,
    removeSavedPass,
    modalState,
    openDoctorPass,
    closeDoctorPass,
    wipeAllMemory,
  }), [
    theme, toggleTheme, authUser, authStatus, workspaceSyncStatus, workspaceSyncError,
    login, signup, applyAuthResponse, logout, continueAsGuest,
    patientVault, patientProfilePayload, updatePatientVault, clearPatientVault,
    sessions, activeSession, currentSessionId, createNewSession, deleteSession, renameSession, selectSession,
    appendMessageToSession, updateMessageInSession, savedPasses, recordSavedPass, clearSavedPasses, loadSamplePasses, removeSavedPass,
    modalState, openDoctorPass, closeDoctorPass, wipeAllMemory,
  ]);

  return (
    <AppContext.Provider value={value}>{children}</AppContext.Provider>
  );
}

