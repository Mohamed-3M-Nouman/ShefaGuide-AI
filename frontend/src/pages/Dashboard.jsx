import { useState, useEffect, useCallback, useRef } from "react";
import {
  fetchEscalations,
  patchEscalationStatus,
  fetchAuditLogs,
  fetchAdminErrors,
  createEscalationEventSource,
} from "../services/api";

const CATEGORY_LABELS_AR = {
  cardiopulmonary: "القلب والصدر والتنفس",
  neurological_ent_ophth: "المخ والأعصاب والعيون والأنف والأذن",
  gastrointestinal: "الجهاز الهضمي والكبد",
  musculoskeletal: "العظام والمفاصل والعمود الفقري",
  systemic_fever_derm: "الحميات والحساسية والجلدية والباطنة",
  unknown: "تقييم مبدئي عام",
};

function translateCategory(category) {
  if (!category) return "طوارئ";
  const key = String(category).trim().toLowerCase();
  return CATEGORY_LABELS_AR[key] || category;
}

function formatDate(isoString) {
  if (!isoString) return "—";
  try {
    const d = new Date(isoString);
    if (Number.isNaN(d.getTime())) return String(isoString);
    return d.toLocaleString("ar-EG", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return String(isoString);
  }
}

export default function Dashboard() {
  const [escalations, setEscalations] = useState([]);
  const [escalationsCount, setEscalationsCount] = useState(0);
  const [escalationFilter, setEscalationFilter] = useState("all");
  const [updatingIds, setUpdatingIds] = useState(() => new Set());

  const [auditLogs, setAuditLogs] = useState([]);
  const [adminErrors, setAdminErrors] = useState([]);
  const [isLoadingErrors, setIsLoadingErrors] = useState(true);
  const [errorsError, setErrorsError] = useState(null);
  const [metrics, setMetrics] = useState({
    total_count: 0,
    escalated_count: 0,
    avg_latency_ms: 0,
  });

  const [isLoadingEscalations, setIsLoadingEscalations] = useState(true);
  const [isLoadingAudit, setIsLoadingAudit] = useState(true);
  const [escalationsError, setEscalationsError] = useState(null);
  const [auditError, setAuditError] = useState(null);
  const [isAuthError, setIsAuthError] = useState(false);
  const [liveAlert, setLiveAlert] = useState(null);
  const [isConnectedSSE, setIsConnectedSSE] = useState(false);

  const eventSourceRef = useRef(null);
  const alertDismissTimeoutRef = useRef(null);
  const audioCtxRef = useRef(null);
  const filterRef = useRef(escalationFilter);
  const authErrorSectionsRef = useRef({
    escalations: false,
    audit: false,
    errors: false,
  });

  useEffect(() => {
    filterRef.current = escalationFilter;
  }, [escalationFilter]);

  const clearSectionError = useCallback((sectionKey, setSectionError) => {
    setSectionError(null);
    authErrorSectionsRef.current[sectionKey] = false;
    setIsAuthError(Object.values(authErrorSectionsRef.current).some(Boolean));
  }, []);

  const handleApiError = useCallback((err, fallbackMsg, sectionKey, setSectionError) => {
    const isAuth = err?.status === 401 || err?.status === 403;
    const msg = isAuth
      ? err?.status === 403
        ? "ليس لديك صلاحية المشرف للوصول إلى هذه البيانات (403)."
        : "انتهت صلاحية جلسة المشرف أو لا يوجد رمز JWT صالح. سجّل الدخول مرة أخرى."
      : err?.message || fallbackMsg;

    if (sectionKey) {
      authErrorSectionsRef.current[sectionKey] = isAuth;
      setIsAuthError(Object.values(authErrorSectionsRef.current).some(Boolean));
    } else if (isAuth) {
      setIsAuthError(true);
    }

    if (setSectionError) {
      setSectionError(msg);
    }
    return msg;
  }, []);

  // Reusable Web AudioContext emergency chime (avoids hitting browser 6-context cap)
  const playEmergencyTone = useCallback(() => {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
        audioCtxRef.current = new AudioCtx();
      }
      const ctx = audioCtxRef.current;
      if (ctx.state === "suspended") {
        ctx.resume().catch(() => {});
      }

      const osc = ctx.createOscillator();
      const gain = ctx.createGain();

      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(440, ctx.currentTime + 0.3);

      gain.setValueAtTime(0.3, ctx.currentTime);
      gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.3);

      osc.connect(gain);
      gain.connect(ctx.destination);

      osc.start();
      osc.stop(ctx.currentTime + 0.35);
    } catch {
      // Non-fatal if blocked by autoplay policy
    }
  }, []);

  useEffect(() => {
    return () => {
      if (audioCtxRef.current && audioCtxRef.current.state !== "closed") {
        audioCtxRef.current.close().catch(() => {});
      }
    };
  }, []);

  const loadEscalations = useCallback(
    async (filterValue = filterRef.current, { isCancelled } = {}) => {
      setIsLoadingEscalations(true);
      try {
        const filterParam = filterValue === "all" ? undefined : filterValue;
        const escData = await fetchEscalations({ status: filterParam, limit: 50 });
        if (isCancelled?.()) return null;
        setEscalations(escData.items || []);
        setEscalationsCount(escData.count ?? escData.items?.length ?? 0);
        clearSectionError("escalations", setEscalationsError);
        return escData;
      } catch (err) {
        if (isCancelled?.()) return null;
        handleApiError(
          err,
          "تعذر الاتصال بالخادم لجلب بلاغات الطوارئ.",
          "escalations",
          setEscalationsError
        );
        return null;
      } finally {
        if (!isCancelled?.()) {
          setIsLoadingEscalations(false);
        }
      }
    },
    [clearSectionError, handleApiError]
  );

  const loadAuditLogs = useCallback(
    async ({ isCancelled } = {}) => {
      setIsLoadingAudit(true);
      try {
        const auditData = await fetchAuditLogs({ limit: 50 });
        if (isCancelled?.()) return null;
        setAuditLogs(auditData.items || []);
        setMetrics({
          total_count: auditData.total_count ?? 0,
          escalated_count: auditData.escalated_count ?? 0,
          avg_latency_ms: Number(auditData.avg_latency_ms ?? 0),
        });
        clearSectionError("audit", setAuditError);
        return auditData;
      } catch (err) {
        if (isCancelled?.()) return null;
        handleApiError(
          err,
          "تعذر الاتصال بالخادم لجلب سجلات التدقيق.",
          "audit",
          setAuditError
        );
        return null;
      } finally {
        if (!isCancelled?.()) {
          setIsLoadingAudit(false);
        }
      }
    },
    [clearSectionError, handleApiError]
  );

  const loadAdminErrorLogs = useCallback(
    async ({ isCancelled } = {}) => {
      setIsLoadingErrors(true);
      try {
        const records = await fetchAdminErrors({ limit: 100 });
        if (isCancelled?.()) return null;
        setAdminErrors(Array.isArray(records) ? records : []);
        clearSectionError("errors", setErrorsError);
        return records;
      } catch (err) {
        if (isCancelled?.()) return null;
        handleApiError(
          err,
          "تعذر الاتصال بالخادم لجلب سجل الأخطاء.",
          "errors",
          setErrorsError
        );
        return null;
      } finally {
        if (!isCancelled?.()) {
          setIsLoadingErrors(false);
        }
      }
    },
    [clearSectionError, handleApiError]
  );

  const reloadAllData = useCallback(async () => {
    await Promise.allSettled([
      loadEscalations(filterRef.current),
      loadAuditLogs(),
      loadAdminErrorLogs(),
    ]);
  }, [loadEscalations, loadAuditLogs, loadAdminErrorLogs]);

  // Initial audit logs load
  useEffect(() => {
    let ignore = false;
    queueMicrotask(() => {
      if (!ignore) loadAuditLogs({ isCancelled: () => ignore });
    });
    return () => {
      ignore = true;
    };
  }, [loadAuditLogs]);

  // Admin-only error log: this endpoint accepts the authenticated admin JWT.
  useEffect(() => {
    let ignore = false;
    queueMicrotask(() => {
      if (!ignore) loadAdminErrorLogs({ isCancelled: () => ignore });
    });
    return () => {
      ignore = true;
    };
  }, [loadAdminErrorLogs]);

  // Load escalations independently when status filter changes
  useEffect(() => {
    let ignore = false;
    queueMicrotask(() => {
      if (!ignore) loadEscalations(escalationFilter, { isCancelled: () => ignore });
    });
    return () => {
      ignore = true;
    };
  }, [escalationFilter, loadEscalations]);

  // Real-time SSE subscription uses the authenticated admin JWT.
  useEffect(() => {
    let ignore = false;
    let es;
    try {
      es = createEscalationEventSource({ replayRecent: false });
      eventSourceRef.current = es;

      es.addEventListener("open", () => {
        if (!ignore) setIsConnectedSSE(true);
      });

      es.addEventListener("connected", () => {
        if (!ignore) setIsConnectedSSE(true);
      });

      es.addEventListener("escalation", (event) => {
        if (ignore) return;
        try {
          const raw = JSON.parse(event.data);
          if (!raw) return;

          playEmergencyTone();

          setLiveAlert({
            session_id: raw.session_id,
            symptom_category: raw.symptom_category,
            recommended_specialty: raw.recommended_specialty,
            detected_red_flags: raw.detected_red_flags || [],
            scrubbed_summary: raw.scrubbed_summary,
            timestamp: formatDate(raw.timestamp || new Date().toISOString()),
          });

          if (alertDismissTimeoutRef.current) {
            clearTimeout(alertDismissTimeoutRef.current);
          }
          alertDismissTimeoutRef.current = setTimeout(() => {
            setLiveAlert(null);
          }, 12000);

          const currentFilter = filterRef.current;
          const filterParam = currentFilter === "all" ? undefined : currentFilter;
          Promise.allSettled([
            fetchEscalations({ status: filterParam, limit: 50 }),
            fetchAuditLogs({ limit: 50 }),
            fetchAdminErrors({ limit: 100 }),
          ]).then(([escResult, auditResult, errorResult]) => {
            if (ignore) return;

            if (escResult.status === "fulfilled") {
              const escData = escResult.value;
              setEscalations(escData.items || []);
              setEscalationsCount(escData.count ?? escData.items?.length ?? 0);
              clearSectionError("escalations", setEscalationsError);
            } else {
              handleApiError(
                escResult.reason,
                "تعذر الاتصال بالخادم لجلب بلاغات الطوارئ.",
                "escalations",
                setEscalationsError
              );
              const incomingId = raw.id || raw.event_id;
              setEscalations((prev) => {
                if (
                  incomingId &&
                  prev.some((item) => item.id === incomingId || item.event_id === incomingId)
                ) {
                  return prev;
                }
                if (currentFilter !== "all" && (raw.status || "pending") !== currentFilter) {
                  return prev;
                }
                setEscalationsCount((c) => c + 1);
                return [
                  {
                    id: incomingId || crypto.randomUUID(),
                    session_id: raw.session_id,
                    created_at: raw.timestamp || new Date().toISOString(),
                    symptom_category: raw.symptom_category,
                    detected_red_flags: raw.detected_red_flags || [],
                    scrubbed_summary: raw.scrubbed_summary || raw.recommended_specialty,
                    status: raw.status || "pending",
                  },
                  ...prev,
                ];
              });
            }

            if (auditResult.status === "fulfilled") {
              const auditData = auditResult.value;
              setAuditLogs(auditData.items || []);
              setMetrics({
                total_count: auditData.total_count ?? 0,
                escalated_count: auditData.escalated_count ?? 0,
                avg_latency_ms: Number(auditData.avg_latency_ms ?? 0),
              });
              clearSectionError("audit", setAuditError);
            } else {
              handleApiError(
                auditResult.reason,
                "تعذر الاتصال بالخادم لجلب سجلات التدقيق.",
                "audit",
                setAuditError
              );
            }

            if (errorResult.status === "fulfilled") {
              const errorData = errorResult.value;
              setAdminErrors(Array.isArray(errorData) ? errorData : []);
              clearSectionError("errors", setErrorsError);
            } else {
              handleApiError(
                errorResult.reason,
                "تعذر تحميل سجل الأخطاء.",
                "errors",
                setErrorsError
              );
            }
          });
        } catch (parseErr) {
          console.warn("SSE JSON parse error:", parseErr);
        }
      });

      es.addEventListener("escalation_updated", (event) => {
        if (ignore) return;
        try {
          const updated = JSON.parse(event.data);
          if (!updated?.id) return;
          const currentFilter = filterRef.current;
          setEscalations((prev) => {
            const exists = prev.some((item) => item.id === updated.id);
            if (!exists) return prev;
            const nextStatus = updated.status;
            if (currentFilter !== "all" && nextStatus !== currentFilter) {
              setEscalationsCount((c) => Math.max(0, c - 1));
              return prev.filter((item) => item.id !== updated.id);
            }
            return prev.map((item) =>
              item.id === updated.id
                ? {
                    ...item,
                    status: nextStatus,
                    acknowledged_at: updated.acknowledged_at ?? item.acknowledged_at,
                    resolved_at: updated.resolved_at ?? item.resolved_at,
                  }
                : item
            );
          });
        } catch (parseErr) {
          console.warn("SSE update JSON parse error:", parseErr);
        }
      });

      es.onerror = () => {
        if (!ignore) setIsConnectedSSE(false);
      };
    } catch (err) {
      console.warn("EventSource setup failed:", err);
      queueMicrotask(() => {
        if (!ignore) setIsConnectedSSE(false);
      });
    }

    return () => {
      ignore = true;
      if (es) es.close();
      eventSourceRef.current = null;
      setIsConnectedSSE(false);
      if (alertDismissTimeoutRef.current) {
        clearTimeout(alertDismissTimeoutRef.current);
      }
    };
  }, [playEmergencyTone, clearSectionError, handleApiError]);

  async function handleStatusChange(escalationId, newStatus) {
    setUpdatingIds((prev) => {
      const next = new Set(prev);
      next.add(escalationId);
      return next;
    });
    clearSectionError("escalations", setEscalationsError);
    try {
      const updated = await patchEscalationStatus(escalationId, newStatus);
      const resolvedStatus = updated.status || newStatus;
      const currentFilter = filterRef.current;

      setEscalations((prev) => {
        if (currentFilter !== "all" && resolvedStatus !== currentFilter) {
          setEscalationsCount((c) => Math.max(0, c - 1));
          return prev.filter(
            (item) => item.id !== escalationId && item.event_id !== escalationId
          );
        }
        return prev.map((item) => {
          if (item.id === escalationId || item.event_id === escalationId) {
            return {
              ...item,
              status: resolvedStatus,
              acknowledged_at: updated.acknowledged_at ?? item.acknowledged_at,
              resolved_at: updated.resolved_at ?? item.resolved_at,
            };
          }
          return item;
        });
      });
    } catch (err) {
      handleApiError(
        err,
        "فشل في تحديث حالة البلاغ.",
        "escalations",
        setEscalationsError
      );
    } finally {
      setUpdatingIds((prev) => {
        const next = new Set(prev);
        next.delete(escalationId);
        return next;
      });
    }
  }

  const isBusy = isLoadingEscalations || isLoadingAudit || isLoadingErrors;
  const avgLatencyNumeric = Number(metrics.avg_latency_ms ?? 0);
  const uniqueActiveErrors = Array.from(
    new Set([escalationsError, auditError, errorsError].filter(Boolean))
  );

  return (
    <main className="min-h-0 flex-1 overflow-y-auto bg-[#F8FAFC] p-4 sm:p-6 dark:bg-[#0F172A]">
      <div className="mx-auto max-w-7xl space-y-6">
        {/* Header */}
        <header className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 pb-4 dark:border-slate-800">
          <div>
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-xl sm:text-2xl font-black text-slate-900 dark:text-white">
                لوحة تحكم الطوارئ وسجلات التدقيق السريري
              </h1>
              <span
                className={`inline-flex items-center gap-1.5 rounded-full px-3 py-0.5 text-xs font-bold ${
                  isConnectedSSE
                    ? "border border-emerald-300 bg-emerald-100 text-emerald-900 dark:border-emerald-700 dark:bg-emerald-950 dark:text-emerald-200"
                    : "bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-300"
                }`}
              >
                <span
                  className={`h-2 w-2 rounded-full ${
                    isConnectedSSE ? "bg-emerald-500 animate-ping motion-reduce:animate-none" : "bg-slate-400"
                  }`}
                />
                <span>
                  {isConnectedSSE ? "متصل لحظياً (Live SSE)" : "غير متصل بالبث"}
                </span>
              </span>
            </div>
            <p className="mt-1 text-xs sm:text-sm text-slate-600 dark:text-slate-400">
              متابعة حالات الطوارئ المصعدة فوراً ومراقبة الامتثال لمعايير Zero-PHI
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span className="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-bold text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-200">
              مصادقة المشرف عبر JWT
            </span>
            <button
              type="button"
              onClick={reloadAllData}
              disabled={isBusy}
              className="flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2 text-xs font-bold text-slate-700 shadow-xs transition-colors hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
            >
              <span>{isBusy ? "جاري التحديث..." : "🔄 تحديث البيانات"}</span>
            </button>
          </div>
        </header>

        {/* Live SSE Alert Banner */}
        {liveAlert && (
          <div
            role="alert"
            className="rounded-2xl border-2 border-[#DC2626] bg-red-50 p-4 shadow-lg dark:bg-red-950/70"
          >
            <div className="flex items-start justify-between gap-4">
              <div className="flex items-start gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-[#DC2626] text-white text-xl font-bold">
                  🚨
                </span>
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-base sm:text-lg font-black text-red-950 dark:text-white">
                      تنبيه طوارئ فوري جديد (Level 4 Escalation)!
                    </h3>
                    <span className="rounded bg-red-200 px-2 py-0.5 text-xs font-bold text-red-900">
                      {liveAlert.timestamp}
                    </span>
                  </div>
                  <p className="mt-1 text-xs sm:text-sm font-semibold text-red-900 dark:text-red-100">
                    رقم الجلسة:{" "}
                    <bdi className="font-en">{liveAlert.session_id}</bdi> —{" "}
                    التوجيه: {liveAlert.recommended_specialty}
                  </p>
                  {liveAlert.detected_red_flags.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {liveAlert.detected_red_flags.map((flag, idx) => (
                        <span
                          key={idx}
                          className="rounded-md bg-red-200 px-2 py-0.5 text-xs font-bold text-red-950"
                        >
                          ⚠️ {flag}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
              <button
                type="button"
                aria-label="إغلاق تنبيه الطوارئ"
                onClick={() => setLiveAlert(null)}
                className="rounded-lg p-1 text-red-700 hover:bg-red-200 text-lg leading-none cursor-pointer dark:text-red-200"
              >
                ✕
              </button>
            </div>
          </div>
        )}

        {uniqueActiveErrors.length > 0 && (
          <div
            role="alert"
            className={`rounded-2xl border p-4 text-xs sm:text-sm font-semibold space-y-1 ${
              isAuthError
                ? "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-200"
                : "border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-200"
            }`}
          >
            {uniqueActiveErrors.map((msg, idx) => (
              <p key={idx}>
                {isAuthError ? "🔐" : "⚠️"} {msg}
              </p>
            ))}
          </div>
        )}

        {/* Top 3 KPI Metric Cards */}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
            <div className="flex items-center justify-between">
              <p className="text-xs font-bold text-slate-500 dark:text-slate-400">
                إجمالي تفاعلات الفرز (Interactions)
              </p>
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-teal-50 text-sm dark:bg-teal-950">
                📊
              </span>
            </div>
            <p className="font-en mt-3 text-3xl font-black text-slate-900 dark:text-white">
              {metrics.total_count}
            </p>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              إجمالي سجلات التدقيق المسجلة عبر المنظومة
            </p>
          </div>

          <div className="rounded-2xl border border-red-200 bg-white p-5 shadow-xs dark:border-red-900/60 dark:bg-slate-900">
            <div className="flex items-center justify-between">
              <p className="text-xs font-bold text-[#DC2626] dark:text-red-400">
                بلاغات الطوارئ المصعدة (Level 4)
              </p>
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-red-50 text-sm dark:bg-red-950">
                🚨
              </span>
            </div>
            <p className="font-en mt-3 text-3xl font-black text-[#DC2626] dark:text-red-400">
              {metrics.escalated_count}
            </p>
            <p className="mt-1 text-xs text-red-600 dark:text-red-300">
              حالات حرجة تم تصعيدها للطوارئ
            </p>
          </div>

          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
            <div className="flex items-center justify-between">
              <p className="text-xs font-bold text-slate-500 dark:text-slate-400">
                متوسط زمن الاستجابة (Latency)
              </p>
              <span className="flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-50 text-sm dark:bg-indigo-950">
                ⚡
              </span>
            </div>
            <p className="font-en mt-3 text-3xl font-black text-slate-900 dark:text-white">
              <span dir="ltr" className="inline-block">
                {Number.isFinite(avgLatencyNumeric) ? avgLatencyNumeric.toFixed(1) : "0.0"}{" "}
                <span className="text-sm font-semibold text-slate-500">ms</span>
              </span>
            </p>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              متوسط سرعة الفرز واستخراج التوصيات
            </p>
          </div>
        </div>

        {/* Section 1: Real-Time SSE Escalation Queue */}
        <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs dark:border-slate-800 dark:bg-slate-900">
          <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 p-4 sm:p-5 dark:border-slate-800">
            <div>
              <div className="flex items-center gap-2">
                <span className="h-3 w-3 rounded-full bg-[#DC2626]" />
                <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-white">
                  بلاغات الطوارئ والمستوى الرابع الحرجة (Active Escalations)
                </h2>
              </div>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                الحالات التي تتطلب توجيهاً فورياً للمستشفى أو الإسعاف — المعروض:{" "}
                {escalationsCount}
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-1.5 rounded-xl bg-slate-100 p-1 text-xs font-semibold dark:bg-slate-800">
              {[
                { id: "all", label: "الكل", activeCls: "bg-white text-slate-900 dark:bg-slate-900 dark:text-white" },
                { id: "pending", label: "قيد الانتظار (Pending)", activeCls: "bg-[#DC2626] text-white" },
                { id: "acknowledged", label: "تم الاستلام (Acknowledged)", activeCls: "bg-[#0284C7] text-white" },
                { id: "resolved", label: "تم الحل (Resolved)", activeCls: "bg-[#16A34A] text-white" },
              ].map((btn) => (
                <button
                  key={btn.id}
                  type="button"
                  onClick={() => setEscalationFilter(btn.id)}
                  className={`rounded-lg px-3 py-1.5 transition-colors cursor-pointer ${
                    escalationFilter === btn.id
                      ? `${btn.activeCls} shadow-xs`
                      : "text-slate-600 hover:text-slate-900 dark:text-slate-300"
                  }`}
                >
                  {btn.label}
                </button>
              ))}
            </div>
          </div>

          {escalationsError && (
            <div role="alert" className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
              {escalationsError}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full min-w-[850px] text-start text-xs sm:text-sm">
              <thead className="border-b border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-800/60 dark:text-slate-300">
                <tr>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    رقم الجلسة
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    التوقيت
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الفئة السريرية
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    علامات الخطر المرصودة
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الحالة الحالية
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    إجراءات المشرف
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                {isLoadingEscalations && escalations.length === 0 ? (
                  <tr>
                    <td
                      colSpan={6}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      جاري تحميل بلاغات الطوارئ...
                    </td>
                  </tr>
                ) : escalations.length === 0 ? (
                  <tr>
                    <td
                      colSpan={6}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      لا توجد بلاغات طوارئ في هذا التصنيف حالياً.
                    </td>
                  </tr>
                ) : (
                  escalations.map((item) => {
                    const status = item.status?.toLowerCase() || "pending";
                    const isPending = status === "pending";
                    const isAck = status === "acknowledged";
                    const isResolved = status === "resolved";
                    const isUpdatingRow = updatingIds.has(item.id);

                    return (
                      <tr
                        key={item.id || item.event_id || item.session_id}
                        className="hover:bg-slate-50/70 dark:hover:bg-slate-800/40 transition-colors align-middle"
                      >
                        <td className="font-en whitespace-nowrap p-3.5 text-slate-700 dark:text-slate-200">
                          <bdi>{item.session_id}</bdi>
                        </td>
                        <td className="whitespace-nowrap p-3.5 text-slate-500 dark:text-slate-400">
                          {formatDate(item.created_at || item.timestamp)}
                        </td>
                        <td className="p-3.5 font-medium text-slate-800 dark:text-slate-200">
                          {translateCategory(item.symptom_category)}
                        </td>
                        <td className="p-3.5">
                          <div className="flex flex-wrap gap-1 max-w-xs">
                            {(item.detected_red_flags || []).length > 0 ? (
                              item.detected_red_flags.map((flag, idx) => (
                                <span
                                  key={idx}
                                  className="rounded bg-red-100 px-2 py-0.5 text-[11px] font-bold text-red-900 dark:bg-red-950 dark:text-red-200"
                                >
                                  {flag}
                                </span>
                              ))
                            ) : (
                              <span className="text-slate-400 text-xs">
                                {item.scrubbed_summary || "بلاغ طوارئ"}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="whitespace-nowrap p-3.5">
                          {isPending && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2.5 py-0.5 text-xs font-bold text-red-800 dark:bg-red-950 dark:text-red-200">
                              <span className="h-1.5 w-1.5 rounded-full bg-red-600 animate-pulse" />
                              قيد الانتظار
                            </span>
                          )}
                          {isAck && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-bold text-sky-800 dark:bg-sky-950 dark:text-sky-200">
                              تم الاستلام
                            </span>
                          )}
                          {isResolved && (
                            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-bold text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200">
                              تم الإنهاء والحل
                            </span>
                          )}
                        </td>
                        <td className="whitespace-nowrap p-3.5">
                          <div className="flex items-center gap-2">
                            {isPending && (
                              <button
                                type="button"
                                disabled={isUpdatingRow}
                                onClick={() =>
                                  handleStatusChange(item.id, "acknowledged")
                                }
                                className="rounded-lg bg-[#0284C7] px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:opacity-50 cursor-pointer transition-colors"
                              >
                                {isUpdatingRow
                                  ? "جاري التحديث..."
                                  : "تأكيد الاستلام"}
                              </button>
                            )}
                            {(isPending || isAck) && (
                              <button
                                type="button"
                                disabled={isUpdatingRow}
                                onClick={() =>
                                  handleStatusChange(item.id, "resolved")
                                }
                                className="rounded-lg bg-[#16A34A] px-2.5 py-1 text-xs font-semibold text-white hover:bg-emerald-700 disabled:opacity-50 cursor-pointer transition-colors"
                              >
                                {isUpdatingRow
                                  ? "جاري التحديث..."
                                  : "إنهاء البلاغ"}
                              </button>
                            )}
                            {isResolved && (
                              <span className="text-xs text-[#16A34A] dark:text-emerald-400 font-bold">
                                مكتمل ✓
                              </span>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>

        {/* Section 2: Zero-PHI Scrubbed Audit Logs Table */}
        <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs dark:border-slate-800 dark:bg-slate-900">
          <div className="border-b border-slate-200 p-4 sm:p-5 dark:border-slate-800">
            <div className="flex items-center gap-2">
              <span className="h-3 w-3 rounded-full bg-[#0D9488]" />
              <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-white">
                سجل التدقيق السريري المطهر (Zero-PHI Scrubbed Audit Trail)
              </h2>
            </div>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              إثبات عدم تسريب أي أرقام هواتف أو أسماء مرضى عبر استبدالها آلياً بعلامة التطهير{" "}
              <code className="font-en rounded bg-slate-100 px-1.5 py-0.5 text-[#0D9488] dark:bg-slate-800">
                [REDACTED]
              </code>
              .
            </p>
          </div>

          {auditError && (
            <div role="alert" className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
              {auditError}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full min-w-[920px] text-start text-xs sm:text-sm">
              <thead className="border-b border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-800/60 dark:text-slate-300">
                <tr>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الجلسة
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الشكوى المطهرة (Zero-PHI Input)
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    المستوى
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    التخصص الموصى به
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    المصادر المرجعية
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الزمن (Latency)
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    التوقيت
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                {isLoadingAudit && auditLogs.length === 0 ? (
                  <tr>
                    <td
                      colSpan={7}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      جاري تحميل سجلات التدقيق...
                    </td>
                  </tr>
                ) : auditLogs.length === 0 ? (
                  <tr>
                    <td
                      colSpan={7}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      لا توجد سجلات تدقيق مسجلة حتى الآن.
                    </td>
                  </tr>
                ) : (
                  auditLogs.map((log) => {
                    const hasLatency =
                      log.latency_ms !== null &&
                      log.latency_ms !== undefined &&
                      Number.isFinite(Number(log.latency_ms));
                    return (
                      <tr
                        key={log.id}
                        className="hover:bg-slate-50/70 dark:hover:bg-slate-800/40 transition-colors align-middle"
                      >
                        <td className="font-en whitespace-nowrap p-3.5 text-slate-700 dark:text-slate-200">
                          <bdi>{log.session_id}</bdi>
                        </td>
                        <td className="p-3.5 max-w-md">
                          <p className="rounded-lg border border-slate-200 bg-slate-50 p-2 text-xs text-slate-800 leading-relaxed whitespace-pre-wrap dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
                            {log.scrubbed_input}
                          </p>
                        </td>
                        <td className="whitespace-nowrap p-3.5">
                          <span
                            className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-bold ${
                              log.urgency_level === 4
                                ? "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-200"
                                : log.urgency_level === 2
                                ? "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-200"
                                : log.urgency_level === 3
                                ? "bg-orange-100 text-orange-800 dark:bg-orange-950 dark:text-orange-200"
                                : "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200"
                            }`}
                          >
                            مستوى {log.urgency_level}
                          </span>
                        </td>
                        <td className="p-3.5 font-medium text-slate-800 dark:text-slate-200">
                          {log.recommended_specialty || "—"}
                        </td>
                        <td className="p-3.5">
                          <div className="flex flex-wrap gap-1 max-w-[160px]">
                            {(log.retrieved_doc_ids || []).length > 0 ? (
                              log.retrieved_doc_ids.map((docId) => (
                                <span
                                  key={docId}
                                  dir="ltr"
                                  className="font-en rounded bg-teal-50 px-1.5 py-0.5 text-[10px] font-bold text-[#0D9488] border border-teal-200 dark:bg-teal-950 dark:border-teal-800 dark:text-teal-300"
                                >
                                  {docId}
                                </span>
                              ))
                            ) : (
                              <span className="text-slate-400 text-xs">—</span>
                            )}
                          </div>
                        </td>
                        <td className="font-en whitespace-nowrap p-3.5 text-slate-600 dark:text-slate-300">
                          {hasLatency ? (
                            <span dir="ltr" className="inline-block">
                              {Number(log.latency_ms).toFixed(1)} ms
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td className="whitespace-nowrap p-3.5 text-slate-500 dark:text-slate-400">
                          {formatDate(log.created_at)}
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </section>

        {/* Section 3: Admin JWT-protected error logs */}
        <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs dark:border-slate-800 dark:bg-slate-900">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 p-4 sm:p-5 dark:border-slate-800">
            <div>
              <div className="flex items-center gap-2">
                <span className="h-3 w-3 rounded-full bg-rose-500" />
                <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-white">
                  سجل أخطاء النظام والنماذج (Admin Errors)
                </h2>
              </div>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                سجلات الأخطاء الفعلية من الخادم، متاحة للمشرف الموثّق فقط.
              </p>
            </div>
            <button
              type="button"
              onClick={loadAdminErrorLogs}
              disabled={isLoadingErrors}
              className="rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs font-bold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            >
              {isLoadingErrors ? "جارٍ التحديث..." : "تحديث سجل الأخطاء"}
            </button>
          </div>
          {errorsError && (
            <div role="alert" className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
              {errorsError}
            </div>
          )}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[850px] text-start text-xs sm:text-sm">
              <thead className="border-b border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-800/60 dark:text-slate-300">
                <tr>
                  <th scope="col" className="p-3.5 text-start font-bold">الوقت</th>
                  <th scope="col" className="p-3.5 text-start font-bold">النوع</th>
                  <th scope="col" className="p-3.5 text-start font-bold">المصدر</th>
                  <th scope="col" className="p-3.5 text-start font-bold">المسار</th>
                  <th scope="col" className="p-3.5 text-start font-bold">الرسالة</th>
                  <th scope="col" className="p-3.5 text-start font-bold">الجلسة</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
                {isLoadingErrors && adminErrors.length === 0 ? (
                  <tr><td colSpan={6} className="p-8 text-center text-slate-500 dark:text-slate-400">جارٍ تحميل سجل الأخطاء...</td></tr>
                ) : adminErrors.length === 0 ? (
                  <tr><td colSpan={6} className="p-8 text-center text-slate-500 dark:text-slate-400">لا توجد سجلات أخطاء متاحة حاليًا.</td></tr>
                ) : (
                  adminErrors.map((item) => (
                    <tr key={item.id} className="align-top hover:bg-slate-50/70 dark:hover:bg-slate-800/40">
                      <td className="whitespace-nowrap p-3.5 text-slate-500 dark:text-slate-400">{formatDate(item.timestamp)}</td>
                      <td className="p-3.5"><span className="rounded-md bg-rose-50 px-2 py-1 font-en font-bold text-rose-800 dark:bg-rose-950/50 dark:text-rose-200">{item.error_type || "—"}</span></td>
                      <td className="p-3.5">{item.source || "server"}</td>
                      <td className="p-3.5 font-en text-slate-600 dark:text-slate-300"><bdi>{item.endpoint || "—"}</bdi></td>
                      <td className="max-w-lg whitespace-pre-wrap break-words p-3.5 text-slate-700 dark:text-slate-200">{item.message || "—"}</td>
                      <td className="p-3.5 font-en text-slate-500 dark:text-slate-400"><bdi>{item.session_id || "—"}</bdi></td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </main>
  );
}
