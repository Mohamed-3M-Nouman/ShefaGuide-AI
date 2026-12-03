import { useState, useEffect, useCallback, useMemo } from "react";
import { AppContext } from "./appContext";
import {
  clearAuthToken,
  fetchCurrentUser,
  getAuthToken,
  loginUser,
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
};

const INITIAL_GUEST_AUTH = {
  mode: "guest",
  role: "guest",
  name: "زائر (بدون بيانات)",
  email: "",
  id: null,
};

function createEmptySession(index = 1) {
  return {
    id: "sess-" + crypto.randomUUID().slice(0, 10),
    title: `محادثة فرز #${index}`,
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

  useEffect(() => {
    const root = document.documentElement;
    root.classList.toggle("dark", theme === "dark");
  }, [theme]);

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
        // /auth/me validates the token but intentionally omits role from UserOut.
        // Read the role claim only after that server-side validation succeeds.
        const role = readValidatedTokenRole() || "patient";
        setAuthUser(toAuthUser(user, role));
        setPatientVault(toPatientVault(user));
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

  const toggleTheme = useCallback(() => {
    setTheme((prev) => (prev === "dark" ? "light" : "dark"));
  }, []);

  const applyAuthResponse = useCallback((response) => {
    if (!response?.access_token || !response?.user || !response?.role) {
      throw new Error("استجابة المصادقة من الخادم غير مكتملة.");
    }
    setAuthToken(response.access_token);
    setAuthUser(toAuthUser(response.user, response.role));
    setPatientVault(toPatientVault(response.user));
    setAuthStatus("authenticated");
    return response;
  }, []);

  const login = useCallback(async (credentials) => {
    return applyAuthResponse(await loginUser(credentials));
  }, [applyAuthResponse]);

  const signup = useCallback(async (payload) => {
    return applyAuthResponse(await signupPatient(payload));
  }, [applyAuthResponse]);

  const logout = useCallback(() => {
    clearAuthToken();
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
  }, []);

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
    const profile = {
      age: validAge,
      gender,
      chronic_conditions: splitProfileList(patientVault.chronicConditions),
      allergies: splitProfileList(patientVault.allergies),
    };
    const hasData = profile.age !== null || profile.gender ||
      profile.chronic_conditions.length || profile.allergies.length;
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
      "ألم حاد ومفاجئ في الصدر مسمع في الكتف الأيسر مع تعرق وضيق تنفس",
      "حرقان شديد في فم المعدة مع ارتجاع مستمر وصعوبة في البلع",
      "إرهاق عام وخمول بسيط غير محدد منذ يومين",
      "ألم خفيف في مفصل الركبة اليمنى بعد المشي لمسافات طويلة",
    ];
    const samples = mockResponses.map((resp, idx) => ({
      passId: `sample-pass-${idx + 1}`,
      sessionId: resp.session_id,
      createdAt: new Date(Date.now() - idx * 600000).toISOString(),
      patientComplaint: sampleComplaints[idx] || "حالة استرشادية",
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
