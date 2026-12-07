/**
 * Centralized API service for ShefaGuide AI.
 * Handles Zero-PHI requests, Voice Triage, Speech Synthesis, Escalations, and SSE streams.
 */

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "").replace(
  /\/+$/,
  ""
);

const AUTH_TOKEN_STORAGE_KEY = "shefaguide_access_token";

export function getAuthToken() {
  try {
    const persisted = window.localStorage.getItem(AUTH_TOKEN_STORAGE_KEY);
    if (persisted) return persisted;
    const legacySessionToken = window.sessionStorage.getItem(AUTH_TOKEN_STORAGE_KEY);
    if (legacySessionToken) {
      window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, legacySessionToken);
      window.sessionStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
      return legacySessionToken;
    }
    return "";
  } catch {
    return "";
  }
}

export function setAuthToken(token) {
  try {
    if (token) {
      window.localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
      window.sessionStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    } else {
      window.localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
      window.sessionStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    }
  } catch (error) {
    console.warn("Unable to persist the authentication token:", error);
  }
}

export function clearAuthToken() {
  setAuthToken("");
}

async function authRequest(path, options = {}) {
  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 30000);
  let response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...options,
      signal: options.signal || controller.signal,
      headers: {
        Accept: "application/json",
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...options.headers,
      },
    });
  } catch (err) {
    if (err?.name === "AbortError") {
      const timeoutError = new Error(
        "انتهت مهلة الاتصال بالخادم. تأكد من تشغيل الخادم وقاعدة البيانات وحاول مرة أخرى.",
        { cause: err }
      );
      timeoutError.status = 504;
      throw timeoutError;
    }
    throw new Error(
      "تعذر الاتصال بالخادم حالياً. تحقق من اتصالك بالإنترنت وحاول مرة أخرى.",
      { cause: err }
    );
  } finally {
    window.clearTimeout(timeoutId);
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const fallbackMsg =
      response.status === 503
        ? "قاعدة بيانات الحسابات غير متاحة حالياً. تأكد من تشغيل قاعدة البيانات وحاول مرة أخرى."
        : `تعذر إكمال الطلب (${response.status})`;
    const error = new Error(
      response.status === 503
        ? fallbackMsg
        : formatErrorDetail(data, fallbackMsg)
    );
    error.status = response.status;
    try {
      error.detail = data?.detail ?? null;
    } catch {
      error.detail = null;
    }
    throw error;
  }
  return data;
}

export function signupPatient(payload) {
  return authRequest("/api/v1/auth/signup", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function loginUser(payload) {
  return authRequest("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function requestPasswordResetOtp(payload) {
  return authRequest("/api/v1/auth/forgot-password", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function resetPasswordWithOtp(payload) {
  return authRequest("/api/v1/auth/reset-password", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function verifyEmailWithOtp(payload) {
  return authRequest("/api/v1/auth/verify-email", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function resendEmailVerification(payload) {
  return authRequest("/api/v1/auth/resend-verification", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function sendTriageSummaryEmail(payload) {
  const token = getAuthToken();
  if (!token) return Promise.reject(new Error("No active session"));
  return authRequest("/api/v1/consultations/send-summary-email", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: JSON.stringify(payload),
  });
}

export function fetchCurrentUser() {
  const token = getAuthToken();
  if (!token) return Promise.reject(new Error("No active session"));
  return authRequest("/api/v1/auth/me", {
    headers: { Authorization: `Bearer ${token}` },
  });
}

export function fetchAccountWorkspace() {
  const token = getAuthToken();
  if (!token) return Promise.reject(new Error("No active session"));
  return authRequest("/api/v1/auth/workspace", {
    headers: { Authorization: `Bearer ${token}` },
  });
}

export function saveAccountWorkspace(
  payload,
  tokenOverride = getAuthToken(),
  options = {}
) {
  const token = tokenOverride;
  if (!token) return Promise.reject(new Error("No active session"));
  return authRequest("/api/v1/auth/workspace", {
    method: "PUT",
    body: JSON.stringify(payload),
    keepalive: Boolean(options.keepalive),
    headers: { Authorization: `Bearer ${token}` },
  });
}

function getSupervisorHeaders(extra = {}) {
  const token = getAuthToken();
  return {
    ...extra,
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}

/**
 * Format FastAPI error payloads (including 422 validation error arrays) cleanly.
 */
function formatErrorDetail(errorData, fallbackMessage) {
  const detail = errorData?.detail;
  if (!detail) return fallbackMessage;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const joined = detail
      .map((item) => item?.msg || (typeof item === "string" ? item : JSON.stringify(item)))
      .filter(Boolean)
      .join(" | ");
    return joined || fallbackMessage;
  }
  if (typeof detail === "object") {
    return detail.message || JSON.stringify(detail);
  }
  return String(detail);
}

/**
 * Standard fallback response when backend is unreachable.
 */
export const SAFE_FALLBACK_RESPONSE = {
  session_id: "offline-fallback",
  urgency_level: 3,
  recommended_specialty: "طبيب عام / طوارئ للفحص المباشر",
  symptom_category: "unknown",
  rationale_ar:
    "تعذر الاتصال بالخادم حالياً — يرجى التوجه لطبيب مختص لتقييم حالتك مباشرة أو مراجعة أقرب مركز طبي.",
  clarifying_questions: [],
  negated_red_flags: [],
  citations: [],
  disclaimer_ar:
    "تنبيه طبي هام: هذا التقييم مبدئي وإرشادي فقط ولا يغني عن الفحص الطبي المباشر أو استشارة الطبيب المختص. في حالات الطوارئ يرجى التوجه لأقرب مستشفى أو الاتصال بالإسعاف (123) فوراً.",
  escalation_triggered: false,
  is_offline_fallback: true,
};

/**
 * Submit patient symptoms for clinical triage evaluation.
 * Strict TriageRequest contract: { session_id, user_input, input_mode }.
 * @param {{ session_id: string, user_input: string, input_mode?: string, signal?: AbortSignal }} payload
 */
export async function sendTriageRequest({
  session_id,
  user_input,
  input_mode = "text",
  patient_profile = null,
  signal,
}) {
  const response = await fetch(`${API_BASE_URL}/api/v1/triage`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      session_id,
      user_input,
      input_mode,
      ...(patient_profile ? { patient_profile } : {}),
    }),
    signal,
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new Error(
      formatErrorDetail(errorData, `خطأ في الخادم (رمز الحالة: ${response.status})`)
    );
  }

  return await response.json();
}

/**
 * Generate structured AI clinical summary for the Doctor Pre-Visit Pass.
 * @param {{ session_id?: string|null, chat_history?: Array<object|string>, patient_profile?: object|null }} [payload]
 * @param {{ signal?: AbortSignal }} [options]
 */
export async function fetchDoctorSummary(
  { session_id = null, chat_history = [], patient_profile = null } = {},
  { signal } = {}
) {
  const base = API_BASE_URL || window.location.origin;
  const response = await fetch(`${base}/api/v1/triage/summary`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      session_id,
      chat_history,
      patient_profile,
    }),
    signal,
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new Error(
      formatErrorDetail(errorData, `تعذر توليد ملخص الطبيب (رمز الحالة: ${response.status})`)
    );
  }

  return await response.json();
}

/**
 * Send voice audio payload for end-to-end voice triage.
 * @param {{ session_id: string, audio_base64?: string|null, filename?: string, language?: string, fallback_text?: string|null, include_synthesis?: boolean, signal?: AbortSignal }} payload
 */
export async function sendVoiceTriage({
  session_id,
  audio_base64,
  filename = "audio.webm",
  language = "ar",
  fallback_text = null,
  include_synthesis = true,
  patient_profile = null,
  signal,
}) {
  const response = await fetch(`${API_BASE_URL}/api/v1/voice/triage`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      session_id,
      audio_base64: audio_base64 || null,
      filename,
      language,
      fallback_text: fallback_text || null,
      include_synthesis,
      ...(patient_profile ? { patient_profile } : {}),
    }),
    signal,
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new Error(
      formatErrorDetail(errorData, `خطأ في معالجة الصوت (رمز الحالة: ${response.status})`)
    );
  }

  return await response.json();
}

/**
 * Request speech synthesis (TTS) for Arabic text with guaranteed disclaimer.
 * @param {{ session_id: string, text: string, include_disclaimer?: boolean, signal?: AbortSignal }} payload
 */
export async function synthesizeVoice({
  session_id,
  text,
  include_disclaimer = true,
  signal,
}) {
  const response = await fetch(`${API_BASE_URL}/api/v1/voice/synthesize`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify({
      session_id,
      text,
      include_disclaimer,
    }),
    signal,
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new Error(
      formatErrorDetail(errorData, `تعذر توليد الصوت (رمز الحالة: ${response.status})`)
    );
  }

  return await response.json();
}

/**
 * Fetch emergency escalations for the supervisor dashboard.
 * @param {{ status?: string, limit?: number }} params
 */
export async function fetchEscalations({
  status,
  limit = 50,
  start_date,
  end_date,
  urgency_level,
} = {}) {
  const base = API_BASE_URL || window.location.origin;
  const url = new URL(`${base}/api/v1/escalations`);
  if (status) url.searchParams.set("status", status);
  if (limit) url.searchParams.set("limit", String(limit));
  if (start_date) url.searchParams.set("start_date", start_date);
  if (end_date) url.searchParams.set("end_date", end_date);
  if (urgency_level) url.searchParams.set("urgency_level", String(urgency_level));

  const response = await fetch(url.toString(), {
    headers: getSupervisorHeaders({ Accept: "application/json" }),
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    const err = new Error(
      formatErrorDetail(errorData, `تعذر جلب بلاغات الطوارئ (${response.status})`)
    );
    err.status = response.status;
    throw err;
  }

  return await response.json();
}

/**
 * Transition escalation status (acknowledged or resolved).
 * @param {string} escalationId
 * @param {"acknowledged" | "resolved"} status
 */
export async function patchEscalationStatus(escalationId, status) {
  const response = await fetch(
    `${API_BASE_URL}/api/v1/escalations/${encodeURIComponent(escalationId)}`,
    {
      method: "PATCH",
      headers: {
        ...getSupervisorHeaders({ "Content-Type": "application/json", Accept: "application/json" }),
      },
      body: JSON.stringify({ status }),
    }
  );

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    const err = new Error(
      formatErrorDetail(errorData, `تعذر تحديث حالة البلاغ (${response.status})`)
    );
    err.status = response.status;
    throw err;
  }

  return await response.json();
}

/**
 * Fetch Zero-PHI audit logs and aggregated metrics.
 * @param {{ limit?: number, escalated_only?: boolean }} params
 */
export async function fetchAuditLogs({ limit = 50, escalated_only = false } = {}) {
  const base = API_BASE_URL || window.location.origin;
  const url = new URL(`${base}/api/v1/audit-logs`);
  if (limit) url.searchParams.set("limit", String(limit));
  if (escalated_only) url.searchParams.set("escalated_only", "true");

  const response = await fetch(url.toString(), {
    headers: getSupervisorHeaders({ Accept: "application/json" }),
  });

  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    const err = new Error(
      formatErrorDetail(errorData, `تعذر جلب سجلات التدقيق (${response.status})`)
    );
    err.status = response.status;
    throw err;
  }

  return await response.json();
}

/**
 * Fetch server/model error records. This endpoint is protected by admin JWT only.
 * @param {{ limit?: number, source?: string }} params
 */
export async function fetchAdminErrors({ limit = 100, source } = {}) {
  const base = API_BASE_URL || window.location.origin;
  const url = new URL("/api/v1/admin/errors", base);
  if (limit) url.searchParams.set("limit", String(limit));
  if (source) url.searchParams.set("source", source);
  const token = getAuthToken();
  const response = await fetch(url.toString(), {
    headers: {
      Accept: "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    const error = new Error(
      formatErrorDetail(errorData, `تعذر جلب سجل الأخطاء (${response.status})`)
    );
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function adminJsonRequest(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: {
      Accept: "application/json",
      ...getSupervisorHeaders(options.headers || {}),
    },
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    const error = new Error(
      formatErrorDetail(errorData, `تعذر إكمال طلب لوحة الأدمن (${response.status})`)
    );
    error.status = response.status;
    throw error;
  }
  return response.json();
}

export async function fetchAdminAnalytics({ start_date, end_date } = {}) {
  const url = new URL("/api/v1/admin/analytics", API_BASE_URL || window.location.origin);
  if (start_date) url.searchParams.set("start_date", start_date);
  if (end_date) url.searchParams.set("end_date", end_date);
  return adminJsonRequest(url.toString());
}

export async function fetchAdminHospitals({ query = "", status = "all" } = {}) {
  const url = new URL("/api/v1/admin/hospitals", API_BASE_URL || window.location.origin);
  if (query) url.searchParams.set("query", query);
  if (status) url.searchParams.set("status", status);
  return adminJsonRequest(url.toString());
}

export async function updateAdminHospitalStatus(hospitalId, payload) {
  return adminJsonRequest(
    new URL(
      `/api/v1/admin/hospitals/${encodeURIComponent(hospitalId)}`,
      API_BASE_URL || window.location.origin
    ).toString(),
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
}

export async function fetchAdminUsers() {
  const url = new URL("/api/v1/admin/users", API_BASE_URL || window.location.origin);
  return adminJsonRequest(url.toString());
}

export async function updateAdminUserRole(userId, role) {
  return adminJsonRequest(
    new URL(
      `/api/v1/admin/users/${encodeURIComponent(userId)}/role`,
      API_BASE_URL || window.location.origin
    ).toString(),
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role }),
    }
  );
}

/**
 * Create an EventSource connection for real-time emergency escalations stream.
 * @param {{ replayRecent?: boolean }} [options]
 */
export function createEscalationEventSource({ replayRecent = false } = {}) {
  const base = API_BASE_URL || window.location.origin;
  const url = new URL("/api/v1/escalations/stream", base);
  url.searchParams.set("replay_recent", replayRecent ? "true" : "false");
  const token = getAuthToken();
  if (token) {
    // Native EventSource cannot set Authorization headers; the backend accepts
    // the admin JWT in this query parameter for this SSE endpoint only.
    url.searchParams.set("access_token", token);
  }
  return new EventSource(url.toString());
}


export async function fetchNearestHospitals({
  latitude,
  longitude,
  limit = 3,
  specialty_hint = null,
  urgency_level = null,
  signal,
} = {}) {
  const base = API_BASE_URL || window.location.origin;
  const payload = {
    latitude,
    longitude,
    limit,
    ...(specialty_hint ? { specialty_hint } : {}),
    ...(typeof urgency_level === "number" && urgency_level >= 1 && urgency_level <= 4
      ? { urgency_level }
      : {}),
  };
  const response = await fetch(`${base}/api/v1/hospitals/nearest`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
    },
    body: JSON.stringify(payload),
    signal,
  });
  if (!response.ok) {
    const errorData = await response.json().catch(() => null);
    throw new Error(
      formatErrorDetail(errorData, `فشل جلب أقرب المستشفيات (${response.status})`)
    );
  }
  return response.json();
}
