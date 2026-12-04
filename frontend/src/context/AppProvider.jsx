import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { AppContext } from "./appContext";
import {
  clearAuthToken,
  fetchCurrentUser,
  getAuthToken,
  loginUser,
  setAuthToken,
  signupPatient,
  updatePatientLocation,
} from "../services/api";
import { mockResponses } from "../data/mockResponses";

const INITIAL_VAULT = {
  age: "",
  gender: "",
  governorate: "",
  chronicConditions: [],
  allergies: "",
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
    createdAt: new Date().toISOString(),
    messages: [],
  };
}

function toPatientVault(user) {
  return {
    ...INITIAL_VAULT,
    age: user?.age == null ? "" : String(user.age),
    gender: user?.gender === "male" ? "ذكر" : user?.gender === "female" ? "أنثى" : "",
    chronicConditions: Array.isArray(user?.chronic_conditions)
      ? user.chronic_conditions
      : [],
    allergies: Array.isArray(user?.allergies) ? user.allergies.join("، ") : "",
    latitude: typeof user?.latitude === "number" ? user.latitude : null,
    longitude: typeof user?.longitude === "number" ? user.longitude : null,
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

function approxDistanceKm(lat1, lon1, lat2, lon2) {
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

const USER_HISTORY_STORAGE_PREFIX = "shefaguide_user_history_v1:";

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

function writeUserHistoryToStorage(user, payload) {
  if (typeof window === "undefined") return;
  const key = getUserHistoryStorageKey(user);
  if (!key) return;
  try {
    window.localStorage.setItem(key, JSON.stringify(payload));
  } catch {
    // ignore quota errors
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

export default function AppProvider({ children }) {
  const [theme, setTheme] = useState("light");
  const [authUser, setAuthUser] = useState(INITIAL_GUEST_AUTH);
  const [authStatus, setAuthStatus] = useState("loading");
  const [patientVault, setPatientVault] = useState(INITIAL_VAULT);
  const [sessions, setSessions] = useState(() => [createEmptySession(1)]);
  const [activeSessionId, setActiveSessionId] = useState(null);
  const currentSessionId = activeSessionId || sessions[0]?.id;
  const [savedPasses, setSavedPasses] = useState([]);
  const [modalState, setModalState] = useState({
    isOpen: false,
    triageData: null,
    patientComplaint: "",
    patientContext: null,
    chatHistory: [],
  });
  const lastSyncedCoordsRef = useRef(null);

  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", theme === "dark");
  }, [theme]);

  useEffect(() => {
    if (authStatus !== "authenticated" || !authUser?.id && !authUser?.email) return;
    writeUserHistoryToStorage(authUser, {
      sessions,
      activeSessionId: currentSessionId,
      savedPasses,
    });
  }, [authStatus, authUser, sessions, currentSessionId, savedPasses]);

  useEffect(() => {
    let cancelled = false;
    async function restoreSession() {
      if (!getAuthToken()) {
        if (!cancelled) setAuthStatus("guest");
        return;
      }
      try {
        const user = await fetchCurrentUser();
        if (cancelled) return;
        const role = readValidatedTokenRole() || "patient";
        const nextAuthUser = toAuthUser(user, role);
        setAuthUser(nextAuthUser);
        const savedHistory = readUserHistoryFromStorage(nextAuthUser);
        if (savedHistory?.sessions) {
          setSessions(savedHistory.sessions);
          setActiveSessionId(savedHistory.activeSessionId || savedHistory.sessions[0]?.id || null);
        }
        if (savedHistory) {
          setSavedPasses(savedHistory.savedPasses);
        }
        const restoredVault = toPatientVault(user);
        setPatientVault(restoredVault);
        if (typeof restoredVault.latitude === "number" && typeof restoredVault.longitude === "number") {
          lastSyncedCoordsRef.current = {
            latitude: restoredVault.latitude,
            longitude: restoredVault.longitude,
          };
        }
        setAuthStatus("authenticated");
      } catch (error) {
        if (cancelled) return;
        clearAuthToken();
        setAuthUser(INITIAL_GUEST_AUTH);
        setPatientVault(INITIAL_VAULT);
        setAuthStatus("guest");
        if (error?.status && error.status !== 401) {
          console.warn("Session restoration failed:", error.message);
        }
      }
    }
    restoreSession();
    return () => {
      cancelled = true;
    };
  }, []);

  // Smart live geolocation watcher: updates local state and syncs to server ONLY if moved > 1 km
  useEffect(() => {
    if (typeof navigator === "undefined" || !navigator.geolocation) return undefined;
    const watchId = navigator.geolocation.watchPosition(
      (position) => {
        const latitude = Number(position.coords.latitude.toFixed(6));
        const longitude = Number(position.coords.longitude.toFixed(6));
        setPatientVault((prev) => {
          if (prev.latitude === latitude && prev.longitude === longitude) return prev;
          return { ...prev, latitude, longitude };
        });
        if (authStatus === "authenticated" && authUser.role === "patient") {
          const prevSynced = lastSyncedCoordsRef.current;
          const movedKm = prevSynced
            ? approxDistanceKm(prevSynced.latitude, prevSynced.longitude, latitude, longitude)
            : Infinity;
          if (movedKm >= 1.0) {
            lastSyncedCoordsRef.current = { latitude, longitude };
            updatePatientLocation({ latitude, longitude }).catch(() => {});
          }
        }
      },
      () => {},
      { enableHighAccuracy: false, maximumAge: 60000, timeout: 10000 }
    );
    return () => {
      navigator.geolocation.clearWatch(watchId);
    };
  }, [authStatus, authUser.role]);

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  const applyAuthResponse = useCallback((response) => {
    if (!response?.access_token || !response?.user || !response?.role) {
      throw new Error("استجابة المصادقة من الخادم غير مكتملة.");
    }
    setAuthToken(response.access_token);
    const nextAuthUser = toAuthUser(response.user, response.role);
    setAuthUser(nextAuthUser);
    const savedHistory = readUserHistoryFromStorage(nextAuthUser);
    if (savedHistory?.sessions) {
      setSessions(savedHistory.sessions);
      setActiveSessionId(savedHistory.activeSessionId || savedHistory.sessions[0]?.id || null);
    } else {
      const fresh = createEmptySession(1);
      setSessions([fresh]);
      setActiveSessionId(fresh.id);
    }
    setSavedPasses(savedHistory?.savedPasses || []);
    const nextVault = toPatientVault(response.user);
    setPatientVault((prev) => ({
      ...nextVault,
      latitude: nextVault.latitude ?? prev.latitude ?? null,
      longitude: nextVault.longitude ?? prev.longitude ?? null,
    }));
    if (typeof nextVault.latitude === "number" && typeof nextVault.longitude === "number") {
      lastSyncedCoordsRef.current = {
        latitude: nextVault.latitude,
        longitude: nextVault.longitude,
      };
    }
    setAuthStatus("authenticated");
    return response;
  }, []);

  const login = useCallback(async ({ email, password, coords = null }) => {
    const response = await loginUser({ email, password });
    const applied = applyAuthResponse(response);
    if (coords && typeof coords.latitude === "number" && typeof coords.longitude === "number") {
      lastSyncedCoordsRef.current = coords;
      setPatientVault((prev) => ({ ...prev, ...coords }));
      updatePatientLocation(coords).catch(() => {});
    }
    return applied;
  }, [applyAuthResponse]);

  const signup = useCallback(async (payload) => {
    return applyAuthResponse(await signupPatient(payload));
  }, [applyAuthResponse]);

  const logout = useCallback(() => {
    clearAuthToken();
    lastSyncedCoordsRef.current = null;
    setAuthUser(INITIAL_GUEST_AUTH);
    setPatientVault(INITIAL_VAULT);
    setAuthStatus("guest");
    const freshSession = createEmptySession(1);
    setSessions([freshSession]);
    setActiveSessionId(freshSession.id);
    setSavedPasses([]);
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

  const patientProfilePayload = useMemo(() => {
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
      ...(hasCoords
        ? { latitude: patientVault.latitude, longitude: patientVault.longitude }
        : {}),
    };
    const hasData =
      profile.age !== null ||
      profile.gender ||
      profile.chronic_conditions.length ||
      profile.allergies.length ||
      hasCoords;
    return hasData ? profile : null;
  }, [patientVault]);

  const createNewSession = useCallback(() => {
    const next = createEmptySession(sessions.length + 1);
    setSessions((prev) => [next, ...prev]);
    setActiveSessionId(next.id);
    return next.id;
  }, [sessions.length]);

  const selectSession = useCallback((sessionId) => {
    setActiveSessionId(sessionId);
  }, []);

  const appendMessageToSession = useCallback((targetSessionId, messageObj, maybeTitle) => {
    setSessions((prev) =>
      prev.map((sess) => {
        if (sess.id !== targetSessionId) return sess;
        const updatedTitle =
          maybeTitle && sess.messages.length === 0
            ? maybeTitle.slice(0, 38) + (maybeTitle.length > 38 ? "..." : "")
            : sess.title;
        return { ...sess, title: updatedTitle, messages: [...sess.messages, messageObj] };
      })
    );
  }, []);

  const activeSession = useMemo(
    () => sessions.find((session) => session.id === currentSessionId) || sessions[0],
    [sessions, currentSessionId]
  );

  const recordSavedPass = useCallback(({ triageData, patientComplaint, chatHistory }) => {
    if (!triageData) return;
    const newPass = {
      passId: "pass-" + crypto.randomUUID().slice(0, 8),
      sessionId: triageData.session_id || currentSessionId,
      createdAt: new Date().toISOString(),
      patientComplaint: patientComplaint || "",
      triageData,
      patientVaultSnapshot: { ...patientVault },
      chatHistory: Array.isArray(chatHistory) ? chatHistory : activeSession?.messages || [],
    };
    setSavedPasses((prev) => [newPass, ...prev]);
  }, [activeSession, currentSessionId, patientVault]);

  const clearSavedPasses = useCallback(() => setSavedPasses([]), []);

  const loadSamplePasses = useCallback(() => {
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
      const existingIds = new Set(prev.map((pass) => pass.passId));
      return [...prev, ...samples.filter((sample) => !existingIds.has(sample.passId))];
    });
  }, [patientVault]);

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
    login,
    signup,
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
    selectSession,
    appendMessageToSession,
    savedPasses,
    recordSavedPass,
    clearSavedPasses,
    loadSamplePasses,
    modalState,
    openDoctorPass,
    closeDoctorPass,
    wipeAllMemory,
  }), [
    theme, toggleTheme, authUser, authStatus, login, signup, logout, continueAsGuest,
    patientVault, patientProfilePayload, updatePatientVault, clearPatientVault,
    sessions, activeSession, currentSessionId, createNewSession, selectSession,
    appendMessageToSession, savedPasses, recordSavedPass, clearSavedPasses, loadSamplePasses,
    modalState, openDoctorPass, closeDoctorPass, wipeAllMemory,
  ]);

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>;
}

