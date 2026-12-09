import { Fragment, useState, useEffect, useCallback, useRef, useMemo } from "react";
import {
  fetchEscalations,
  patchEscalationStatus,
  fetchAuditLogs,
  fetchAdminErrors,
  fetchAdminAnalytics,
  createEscalationEventSource,
} from "../services/api";
import AdminHospitalManagement from "./AdminHospitalManagement";
import AdminUserManagement from "./AdminUserManagement";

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

function resolveEffectiveUrgency(record, forceEscalated = false) {
  const rawLevel = Number(record?.urgency_level ?? 1);
  const specialty = String(record?.recommended_specialty || "");
  const isHospitalLookup = specialty.includes("أقرب مستشفى");
  const isEmergency =
    Boolean(forceEscalated) ||
    Boolean(record?.escalation_triggered) ||
    (!isHospitalLookup &&
      (specialty.includes("طوارئ") || specialty.includes("الإسعاف")));
  if (isEmergency && rawLevel < 4) {
    return 4;
  }
  return Number.isFinite(rawLevel) && rawLevel >= 1 ? rawLevel : 1;
}

function getUrgencyBadgeClass(urgencyLevel) {
  if (urgencyLevel === 4) {
    return "bg-red-100 text-red-800 dark:bg-red-950/80 dark:text-red-200 border border-red-200 dark:border-red-900";
  }
  if (urgencyLevel === 3) {
    return "bg-orange-100 text-orange-800 dark:bg-orange-950/80 dark:text-orange-200 border border-orange-200 dark:border-orange-900";
  }
  if (urgencyLevel === 2) {
    return "bg-sky-100 text-sky-800 dark:bg-sky-950/80 dark:text-sky-200 border border-sky-200 dark:border-sky-900";
  }
  return "bg-emerald-100 text-emerald-800 dark:bg-emerald-950/80 dark:text-emerald-200 border border-emerald-200 dark:border-emerald-900";
}

function formatLatencySeconds(msValue) {
  const num = Number(msValue);
  if (!Number.isFinite(num) || num <= 0) return "0.0 ثانية";
  return `${(num / 1000).toFixed(1)} ثانية`;
}

function getAuditDocRefs(log) {
  if (Array.isArray(log?.retrieved_docs) && log.retrieved_docs.length > 0) {
    return log.retrieved_docs;
  }
  const ids = Array.isArray(log?.retrieved_doc_ids) ? log.retrieved_doc_ids : [];
  return ids.map((docId) => ({
    doc_id: docId,
    url: `https://www.who.int/health-topics/primary-health-care`,
    title: docId,
    source: "",
  }));
}

function escapeCsv(value) {
  const text = value == null ? "" : String(value);
  return `"${text.replace(/"/g, '""')}"`;
}

function downloadEscalationsCsv(items) {
  const rows = [
    ["وقت البلاغ", "مستوى الخطورة", "الحالة", "التصنيف", "ملخص منقح", "علامات حمراء"],
    ...items.map((item) => [
      item.created_at,
      item.urgency_level,
      item.status,
      item.symptom_category,
      item.scrubbed_summary,
      Array.isArray(item.detected_red_flags) ? item.detected_red_flags.join(" | ") : "",
    ]),
  ];
  const csv = `\uFEFF${rows.map((row) => row.map(escapeCsv).join(",")).join("\r\n")}`;
  const blobUrl = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = `shefaguide-critical-alerts-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(blobUrl);
}

export default function Dashboard() {
  const [escalations, setEscalations] = useState([]);
  const [escalationsCount, setEscalationsCount] = useState(0);
  const [escalationFilter, setEscalationFilter] = useState("all");
  const [alertLevelFilter, setAlertLevelFilter] = useState("all");
  const [filterStartDate, setFilterStartDate] = useState("");
  const [filterEndDate, setFilterEndDate] = useState("");
  const [analytics, setAnalytics] = useState({
    total_assessments: 0,
    critical_assessments: 0,
    critical_percentage: 0,
    top_specialties: [],
    active_governorates: [],
  });
  const [isLoadingAnalytics, setIsLoadingAnalytics] = useState(true);
  const [analyticsError, setAnalyticsError] = useState(null);
  const [activeTab, setActiveTab] = useState("overview");
  const [updatingIds, setUpdatingIds] = useState(() => new Set());

  const [auditLogs, setAuditLogs] = useState([]);
  const [expandedSessions, setExpandedSessions] = useState(() => ({}));
  const [auditSearchQuery, setAuditSearchQuery] = useState("");
  const [auditLevelFilter, setAuditLevelFilter] = useState("all");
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
  const alertFilterRef = useRef({
    urgencyLevel: alertLevelFilter,
    startDate: filterStartDate,
    endDate: filterEndDate,
  });
  const authErrorSectionsRef = useRef({
    escalations: false,
    audit: false,
    errors: false,
    analytics: false,
  });

  useEffect(() => {
    filterRef.current = escalationFilter;
  }, [escalationFilter]);

  useEffect(() => {
    alertFilterRef.current = {
      urgencyLevel: alertLevelFilter,
      startDate: filterStartDate,
      endDate: filterEndDate,
    };
  }, [alertLevelFilter, filterEndDate, filterStartDate]);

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
        const escData = await fetchEscalations({
          status: filterParam,
          limit: 500,
          start_date: filterStartDate || undefined,
          end_date: filterEndDate || undefined,
          urgency_level: alertLevelFilter === "all" ? undefined : Number(alertLevelFilter),
        });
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
    [alertLevelFilter, clearSectionError, filterEndDate, filterStartDate, handleApiError]
  );

  const loadAnalytics = useCallback(
    async ({ isCancelled } = {}) => {
      setIsLoadingAnalytics(true);
      try {
        const result = await fetchAdminAnalytics({
          start_date: filterStartDate || undefined,
          end_date: filterEndDate || undefined,
        });
        if (isCancelled?.()) return null;
        setAnalytics(result);
        clearSectionError("analytics", setAnalyticsError);
        return result;
      } catch (err) {
        if (isCancelled?.()) return null;
        handleApiError(
          err,
          "تعذر تحميل مؤشرات لوحة التحكم.",
          "analytics",
          setAnalyticsError
        );
        return null;
      } finally {
        if (!isCancelled?.()) setIsLoadingAnalytics(false);
      }
    },
    [clearSectionError, filterEndDate, filterStartDate, handleApiError]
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
      loadAnalytics(),
    ]);
  }, [loadEscalations, loadAuditLogs, loadAdminErrorLogs, loadAnalytics]);

  useEffect(() => {
    let ignore = false;
    queueMicrotask(() => {
      if (!ignore) loadAnalytics({ isCancelled: () => ignore });
    });
    return () => {
      ignore = true;
    };
  }, [loadAnalytics]);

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
                const alertFilters = alertFilterRef.current;
                const urgencyLevel = Number(raw.urgency_level || 4);
                const alertDate = String(raw.timestamp || new Date().toISOString()).slice(0, 10);
                if (
                  (alertFilters.urgencyLevel !== "all" &&
                    urgencyLevel !== Number(alertFilters.urgencyLevel)) ||
                  (alertFilters.startDate && alertDate < alertFilters.startDate) ||
                  (alertFilters.endDate && alertDate > alertFilters.endDate)
                ) {
                  return prev;
                }
                setEscalationsCount((c) => c + 1);
                return [
                  {
                    id: incomingId || crypto.randomUUID(),
                    session_id: raw.session_id,
                    created_at: raw.timestamp || new Date().toISOString(),
                    symptom_category: raw.symptom_category,
                    urgency_level: urgencyLevel,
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

  const isBusy =
    isLoadingEscalations || isLoadingAudit || isLoadingErrors || isLoadingAnalytics;
  const avgLatencyNumeric = Number(metrics.avg_latency_ms ?? 0);
  const uniqueActiveErrors = Array.from(
    new Set([escalationsError, auditError, errorsError, analyticsError].filter(Boolean))
  );

  const groupedAuditSessions = useMemo(() => {
    const map = new Map();
    for (const log of auditLogs) {
      const sid = log.session_id || log.id;
      if (!map.has(sid)) {
        map.set(sid, []);
      }
      map.get(sid).push(log);
    }

    const groups = [];
    for (const [sessionId, logs] of map.entries()) {
      const sortedAsc = [...logs].sort((a, b) => {
        const ta = a.created_at ? new Date(a.created_at).getTime() : 0;
        const tb = b.created_at ? new Date(b.created_at).getTime() : 0;
        return ta - tb;
      });
      const latestLog = sortedAsc[sortedAsc.length - 1];
      const hasEscalation = sortedAsc.some((l) => resolveEffectiveUrgency(l) === 4);
      const effectiveUrgency = Math.max(...sortedAsc.map((l) => resolveEffectiveUrgency(l, hasEscalation)));

      const uniqueDocsMap = new Map();
      for (const l of sortedAsc) {
        for (const doc of getAuditDocRefs(l)) {
          if (doc?.doc_id && !uniqueDocsMap.has(doc.doc_id)) {
            uniqueDocsMap.set(doc.doc_id, doc);
          }
        }
      }

      const validLatencies = sortedAsc
        .map((l) => Number(l.latency_ms))
        .filter((n) => Number.isFinite(n));
      const avgSessionLatency =
        validLatencies.length > 0
          ? validLatencies.reduce((acc, v) => acc + v, 0) / validLatencies.length
          : null;

      groups.push({
        session_id: sessionId,
        logs: sortedAsc,
        latestLog,
        hasEscalation,
        effectiveUrgency,
        uniqueDocs: Array.from(uniqueDocsMap.values()),
        avgLatencyMs: avgSessionLatency,
        latestTimeMs: latestLog?.created_at
          ? new Date(latestLog.created_at).getTime()
          : 0,
      });
    }

    return groups.sort((a, b) => b.latestTimeMs - a.latestTimeMs);
  }, [auditLogs]);

  const filteredAuditSessions = useMemo(() => {
    const q = auditSearchQuery.trim().toLowerCase();
    return groupedAuditSessions.filter((group) => {
      if (auditLevelFilter === "4" && group.effectiveUrgency !== 4) return false;
      if (auditLevelFilter === "3" && group.effectiveUrgency !== 3) return false;
      if (auditLevelFilter === "low" && group.effectiveUrgency > 2) return false;
      if (!q) return true;
      const inSession = String(group.session_id || "").toLowerCase().includes(q);
      const inInput = group.logs.some((l) => String(l.scrubbed_input || "").toLowerCase().includes(q));
      const inSpecialty = group.logs.some((l) => String(l.recommended_specialty || "").toLowerCase().includes(q));
      return inSession || inInput || inSpecialty;
    });
  }, [groupedAuditSessions, auditSearchQuery, auditLevelFilter]);

  const allAuditExpanded =
    filteredAuditSessions.length > 0 &&
    filteredAuditSessions.every((g) => Boolean(expandedSessions[g.session_id]));

  const toggleSessionExpand = useCallback((sessionId) => {
    setExpandedSessions((prev) => ({
      ...prev,
      [sessionId]: !prev[sessionId],
    }));
  }, []);

  const toggleExpandAllSessions = useCallback(() => {
    setExpandedSessions((prev) => {
      const currentlyAll =
        filteredAuditSessions.length > 0 &&
        filteredAuditSessions.every((g) => Boolean(prev[g.session_id]));
      if (currentlyAll) return {};
      const next = {};
      for (const g of filteredAuditSessions) {
        next[g.session_id] = true;
      }
      return next;
    });
  }, [filteredAuditSessions]);

  const renderDocLinks = (docs, maxVisible = null) => {
    if (!docs || docs.length === 0) {
      return <span className="text-slate-400 text-xs">—</span>;
    }
    const visible = maxVisible ? docs.slice(0, maxVisible) : docs;
    const remaining = maxVisible ? Math.max(0, docs.length - maxVisible) : 0;

    return (
      <div className="flex flex-wrap items-center gap-1.5">
        {visible.map((doc) => (
          <a
            key={doc.doc_id}
            href={doc.url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => e.stopPropagation()}
            title={
              doc.title
                ? `${doc.title}${doc.source ? ` (${doc.source})` : ""} — اضغط لفتح المصدر`
                : `فتح المصدر ${doc.doc_id}`
            }
            dir="ltr"
            className="font-en inline-flex items-center gap-1 rounded-md border border-teal-200 bg-teal-50 px-2 py-0.5 text-[11px] font-bold text-[#0D9488] transition-colors hover:border-[#0D9488] hover:bg-teal-100 dark:border-teal-800 dark:bg-teal-950/70 dark:text-teal-300 dark:hover:border-teal-500 dark:hover:bg-teal-900/70"
          >
            <span>{doc.doc_id}</span>
            <span aria-hidden="true" className="text-[10px] opacity-75">
              ↗
            </span>
          </a>
        ))}
        {remaining > 0 && (
          <span
            dir="ltr"
            className="font-en inline-flex items-center rounded-md border border-slate-200 bg-slate-100 px-1.5 py-0.5 text-[10px] font-bold text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
          >
            +{remaining}
          </span>
        )}
      </div>
    );
  };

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

        <nav
          role="tablist"
          aria-label="أقسام لوحة التحكم"
          className="flex flex-wrap gap-2 border-b border-slate-200 pb-3 dark:border-slate-800"
        >
          {[
            { id: "overview", label: "المؤشرات والبلاغات" },
            { id: "hospitals", label: "مراجعة المستشفيات" },
            { id: "users", label: "إدارة المستخدمين والصلاحيات" },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              id={`dashboard-tab-${tab.id}`}
              aria-controls="dashboard-tabpanel"
              aria-selected={activeTab === tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`rounded-xl px-4 py-2 text-xs font-bold transition-colors ${
                activeTab === tab.id
                  ? "bg-[#0D9488] text-white shadow-xs"
                  : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </nav>

        <div
          id="dashboard-tabpanel"
          role="tabpanel"
          aria-labelledby={`dashboard-tab-${activeTab}`}
          tabIndex={0}
          className="space-y-6"
        >
          {activeTab === "hospitals" ? (
            <AdminHospitalManagement />
          ) : activeTab === "users" ? (
            <AdminUserManagement />
          ) : (
            <>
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

        <section className="space-y-4">
          <div className="flex flex-wrap items-end gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-900">
            <label className="space-y-1">
              <span className="block text-[11px] font-bold text-slate-600 dark:text-slate-300">من تاريخ</span>
              <input
                type="date"
                value={filterStartDate}
                max={filterEndDate || undefined}
                onChange={(event) => setFilterStartDate(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-950 dark:text-white"
              />
            </label>
            <label className="space-y-1">
              <span className="block text-[11px] font-bold text-slate-600 dark:text-slate-300">إلى تاريخ</span>
              <input
                type="date"
                value={filterEndDate}
                min={filterStartDate || undefined}
                onChange={(event) => setFilterEndDate(event.target.value)}
                className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-950 dark:text-white"
              />
            </label>
            <p className="pb-2 text-[11px] text-slate-500 dark:text-slate-400">
              اترك التاريخين فارغين لعرض كل الفترات المسجلة.
            </p>
            {analyticsError && (
              <p role="alert" className="basis-full text-xs font-semibold text-rose-700 dark:text-rose-300">
                {analyticsError}
              </p>
            )}
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <p className="text-xs font-bold text-slate-500 dark:text-slate-400">إجمالي التقييمات</p>
              <p className="mt-3 text-3xl font-black text-slate-900 dark:text-white">
                {isLoadingAnalytics ? "…" : Number(analytics.total_assessments || 0).toLocaleString("ar-EG")}
              </p>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">ضمن الفترة المحددة</p>
            </div>
            <div className="rounded-2xl border border-red-200 bg-red-50 p-5 shadow-xs dark:border-red-900 dark:bg-red-950/30">
              <p className="text-xs font-bold text-red-800 dark:text-red-200">التقييمات الحرجة (Level 4)</p>
              <p className="mt-3 text-3xl font-black text-red-950 dark:text-white">
                {isLoadingAnalytics ? "…" : Number(analytics.critical_assessments || 0).toLocaleString("ar-EG")}
              </p>
              <p className="mt-1 text-xs text-red-800 dark:text-red-200">
                {Number(analytics.critical_percentage || 0).toLocaleString("ar-EG")}% من التقييمات
              </p>
            </div>
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <p className="text-xs font-bold text-slate-500 dark:text-slate-400">متوسط زمن الاستجابة</p>
              <p className="mt-3 text-3xl font-black text-slate-900 dark:text-white">{formatLatencySeconds(avgLatencyNumeric)}</p>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                {Number.isFinite(avgLatencyNumeric) ? Math.round(avgLatencyNumeric).toLocaleString("ar-EG") : 0} مللي ثانية
              </p>
            </div>
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs dark:border-slate-800 dark:bg-slate-900">
              <p className="text-xs font-bold text-slate-500 dark:text-slate-400">أكثر تخصص طلباً</p>
              <p className="mt-3 line-clamp-2 text-lg font-black text-slate-900 dark:text-white">
                {analytics.top_specialties?.[0]?.specialty
                  ? translateCategory(analytics.top_specialties[0].specialty)
                  : "لا توجد بيانات"}
              </p>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
                {Number(analytics.top_specialties?.[0]?.count || 0).toLocaleString("ar-EG")} تقييم
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
              <h2 className="text-sm font-bold text-slate-900 dark:text-white">أكثر التخصصات طلباً</h2>
              {analytics.top_specialties?.length ? (
                <ol className="mt-3 space-y-2">
                  {analytics.top_specialties.map((item, index) => (
                    <li key={`${item.specialty}-${index}`} className="flex justify-between gap-3 text-xs">
                      <span className="font-semibold text-slate-700 dark:text-slate-200">{translateCategory(item.specialty)}</span>
                      <span className="shrink-0 text-slate-500">{Number(item.count || 0).toLocaleString("ar-EG")}</span>
                    </li>
                  ))}
                </ol>
              ) : <p className="mt-3 text-xs text-slate-500">لا توجد بيانات تخصصات في الفترة المحددة.</p>}
            </div>
            <div className="rounded-2xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
              <h2 className="text-sm font-bold text-slate-900 dark:text-white">المحافظات الأكثر نشاطاً</h2>
              {analytics.active_governorates?.length ? (
                <ol className="mt-3 space-y-2">
                  {analytics.active_governorates.map((item, index) => (
                    <li key={`${item.governorate}-${index}`} className="flex justify-between gap-3 text-xs">
                      <span className="font-semibold text-slate-700 dark:text-slate-200">{item.governorate}</span>
                      <span className="shrink-0 text-slate-500">{Number(item.count || 0).toLocaleString("ar-EG")} تفاعل</span>
                    </li>
                  ))}
                </ol>
              ) : <p className="mt-3 text-xs text-slate-500">لا توجد بيانات محافظات في الفترة المحددة.</p>}
            </div>
          </div>
        </section>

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
            <div className="flex flex-wrap items-center gap-2">
              <label>
                <span className="sr-only">فلترة حالة البلاغ</span>
                <select
                  value={escalationFilter}
                  onChange={(event) => setEscalationFilter(event.target.value)}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                >
                  <option value="all">كل الحالات</option>
                  <option value="pending">قيد الانتظار</option>
                  <option value="acknowledged">تم الاطلاع</option>
                  <option value="resolved">تم الحل</option>
                </select>
              </label>
              <label>
                <span className="sr-only">فلترة مستوى الخطورة</span>
                <select
                  value={alertLevelFilter}
                  onChange={(event) => setAlertLevelFilter(event.target.value)}
                  className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                >
                  <option value="all">كل مستويات الخطورة</option>
                  <option value="4">المستوى 4</option>
                  <option value="3">المستوى 3</option>
                  <option value="2">المستوى 2</option>
                  <option value="1">المستوى 1</option>
                </select>
              </label>
              <button
                type="button"
                onClick={() => downloadEscalationsCsv(escalations)}
                disabled={escalations.length === 0}
                className="rounded-lg bg-teal-700 px-3 py-2 text-xs font-bold text-white hover:bg-teal-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                تصدير النتائج CSV
              </button>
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
                    الخطورة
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
                      colSpan={7}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      جاري تحميل بلاغات الطوارئ...
                    </td>
                  </tr>
                ) : escalations.length === 0 ? (
                  <tr>
                    <td
                      colSpan={7}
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
                        <td className="whitespace-nowrap p-3.5">
                          <span className={`rounded-full px-2 py-1 text-[10px] font-bold ${getUrgencyBadgeClass(Number(item.urgency_level || 4))}`}>
                            المستوى {Number(item.urgency_level || 4)}
                          </span>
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
          <div className="flex flex-wrap items-center justify-between gap-4 border-b border-slate-200 p-4 sm:p-5 dark:border-slate-800">
            <div>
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

            {groupedAuditSessions.length > 0 && (
              <div className="flex flex-wrap items-center gap-2.5">
                <span className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-semibold text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300">
                  {filteredAuditSessions.length} من {groupedAuditSessions.length} جلسة • {auditLogs.length} سجل
                </span>
                <button
                  type="button"
                  onClick={toggleExpandAllSessions}
                  className="rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-xs font-bold text-slate-700 transition-colors hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700 cursor-pointer"
                >
                  {allAuditExpanded ? "طي الكل ▲" : "توسيع الكل ▼"}
                </button>
              </div>
            )}
          </div>

          {groupedAuditSessions.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-slate-50/60 px-4 py-3 sm:px-5 dark:border-slate-800 dark:bg-slate-800/30">
              <div className="relative flex-1 min-w-[220px] max-w-md">
                <input
                  type="search"
                  value={auditSearchQuery}
                  onChange={(e) => setAuditSearchQuery(e.target.value)}
                  placeholder="بحث برقم الجلسة (sess-...) أو الشكوى أو التخصص..."
                  aria-label="بحث في سجل التدقيق"
                  className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                />
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                {[
                  { id: "all", label: "الكل" },
                  { id: "4", label: "🚨 مستوى 4 (طوارئ)" },
                  { id: "3", label: "🟠 مستوى 3" },
                  { id: "low", label: "🟢 مستوى 1-2" },
                ].map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    onClick={() => setAuditLevelFilter(opt.id)}
                    className={`rounded-xl px-3 py-1.5 text-xs font-bold transition-colors cursor-pointer ${
                      auditLevelFilter === opt.id
                        ? "bg-[#0D9488] text-white shadow-xs"
                        : "border border-slate-200 bg-white text-slate-600 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-300 dark:hover:bg-slate-800"
                    }`}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {auditError && (
            <div role="alert" className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200">
              {auditError}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full min-w-[960px] text-start text-xs sm:text-sm">
              <thead className="border-b border-slate-200 bg-slate-50/90 text-slate-600 dark:border-slate-800 dark:bg-slate-800/70 dark:text-slate-300">
                <tr>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    الجلسة
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    آخر شكوى مطهرة (Zero-PHI Input)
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
                    متوسط الزمن
                  </th>
                  <th scope="col" className="p-3.5 text-start font-bold">
                    آخر تحديث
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
                ) : filteredAuditSessions.length === 0 ? (
                  <tr>
                    <td
                      colSpan={7}
                      className="p-8 text-center text-slate-500 dark:text-slate-400 font-medium"
                    >
                      {groupedAuditSessions.length === 0
                        ? "لا توجد سجلات تدقيق مسجلة حتى الآن."
                        : "لا توجد جلسات مطابقة لعبارة البحث أو مستوى الخطورة المحدد."}
                    </td>
                  </tr>
                ) : (
                  filteredAuditSessions.map((group) => {
                    const isExpanded = Boolean(expandedSessions[group.session_id]);
                    const latest = group.latestLog;
                    const hasAvgLatency =
                      group.avgLatencyMs !== null &&
                      Number.isFinite(group.avgLatencyMs);

                    return (
                      <Fragment key={group.session_id}>
                        <tr
                          onClick={() => toggleSessionExpand(group.session_id)}
                          aria-expanded={isExpanded}
                          className={`cursor-pointer transition-colors align-middle ${
                            isExpanded
                              ? "bg-teal-50/40 dark:bg-teal-950/20"
                              : "hover:bg-slate-50/80 dark:hover:bg-slate-800/40"
                          }`}
                        >
                          <td className="whitespace-nowrap p-3.5 text-slate-700 dark:text-slate-200">
                            <div className="flex items-center gap-2.5">
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  toggleSessionExpand(group.session_id);
                                }}
                                aria-label={
                                  isExpanded
                                    ? `طي تفاصيل الجلسة ${group.session_id}`
                                    : `توسيع تفاصيل الجلسة ${group.session_id}`
                                }
                                className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border text-xs transition-transform ${
                                  isExpanded
                                    ? "border-[#0D9488] bg-[#0D9488] text-white"
                                    : "border-slate-200 bg-slate-50 text-slate-600 hover:border-slate-300 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                                }`}
                              >
                                {isExpanded ? "▾" : "▸"}
                              </button>
                              <div className="flex flex-col gap-1">
                                <span className="font-en font-bold text-slate-800 dark:text-slate-100">
                                  <bdi>{group.session_id}</bdi>
                                </span>
                                <div className="flex items-center gap-1.5">
                                  <span className="inline-flex items-center rounded-md bg-slate-100 px-1.5 py-0.5 text-[11px] font-bold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                                    {group.logs.length}{" "}
                                    {group.logs.length === 1 ? "تفاعل" : "تفاعلات"}
                                  </span>
                                  {group.hasEscalation && (
                                    <span className="inline-flex items-center rounded-md bg-red-50 px-1.5 py-0.5 text-[10px] font-bold text-red-700 border border-red-200 dark:bg-red-950/60 dark:border-red-900 dark:text-red-300">
                                      تصعيد طارئ
                                    </span>
                                  )}
                                </div>
                              </div>
                            </div>
                          </td>
                          <td className="p-3.5 max-w-sm">
                            <p
                              title={latest.scrubbed_input}
                              className="line-clamp-2 rounded-xl border border-slate-200/80 bg-slate-50/80 px-3 py-2 text-xs text-slate-800 leading-relaxed dark:border-slate-700/80 dark:bg-slate-800/70 dark:text-slate-200"
                            >
                              {latest.scrubbed_input}
                            </p>
                          </td>
                          <td className="whitespace-nowrap p-3.5">
                            <span
                              className={`inline-block rounded-full px-2.5 py-0.5 text-xs font-bold ${getUrgencyBadgeClass(
                                group.effectiveUrgency
                              )}`}
                            >
                              {group.effectiveUrgency === 4
                                ? "مستوى 4 • طوارئ"
                                : `مستوى ${group.effectiveUrgency}`}
                            </span>
                          </td>
                          <td className="p-3.5 max-w-[210px] text-xs font-medium text-slate-800 dark:text-slate-200">
                            {latest.recommended_specialty || "—"}
                          </td>
                          <td className="p-3.5 max-w-[260px]">
                            {renderDocLinks(group.uniqueDocs, 3)}
                          </td>
                          <td className="whitespace-nowrap p-3.5 text-xs font-semibold text-slate-700 dark:text-slate-200">
                            {hasAvgLatency ? (
                              <div className="flex flex-col">
                                <span>{formatLatencySeconds(group.avgLatencyMs)}</span>
                                <span dir="ltr" className="font-en text-[10px] font-normal text-slate-400">
                                  {Math.round(group.avgLatencyMs).toLocaleString("en-US")} ms
                                </span>
                              </div>
                            ) : (
                              "—"
                            )}
                          </td>
                          <td className="whitespace-nowrap p-3.5 text-xs text-slate-500 dark:text-slate-400">
                            {formatDate(latest.created_at)}
                          </td>
                        </tr>

                        {isExpanded && (
                          <tr className="bg-slate-50/70 dark:bg-slate-950/50">
                            <td colSpan={7} className="p-4 sm:p-5">
                              <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-900/90">
                                <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5 dark:border-slate-800">
                                  <div className="flex items-center gap-2 text-xs font-bold text-slate-700 dark:text-slate-200">
                                    <span className="h-2 w-2 rounded-full bg-[#0D9488]" />
                                    <span>سجل تفاعلات الجلسة:</span>
                                    <code className="font-en rounded bg-slate-100 px-2 py-0.5 text-[#0D9488] dark:bg-slate-800">
                                      {group.session_id}
                                    </code>
                                  </div>
                                  <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                                    إجمالي التفاعلات: {group.logs.length}
                                  </span>
                                </div>

                                <div className="space-y-3">
                                  {group.logs.map((turn, idx) => {
                                    const turnHasLatency =
                                      turn.latency_ms !== null &&
                                      turn.latency_ms !== undefined &&
                                      Number.isFinite(Number(turn.latency_ms));
                                    const turnDocs = getAuditDocRefs(turn);

                                    return (
                                      <div
                                        key={turn.id}
                                        className="rounded-xl border border-slate-200/90 bg-slate-50/60 p-3.5 dark:border-slate-800 dark:bg-slate-800/40"
                                      >
                                        <div className="flex flex-wrap items-center justify-between gap-2 mb-2.5">
                                          <div className="flex flex-wrap items-center gap-2">
                                            <span className="font-en rounded-lg bg-slate-200/80 px-2 py-0.5 text-[11px] font-extrabold text-slate-700 dark:bg-slate-700 dark:text-slate-200">
                                              #{idx + 1}
                                            </span>
                                            {(() => {
                                              const turnLevel = resolveEffectiveUrgency(turn, group.hasEscalation);
                                              return (
                                                <span
                                                  className={`inline-block rounded-full px-2.5 py-0.5 text-[11px] font-bold ${getUrgencyBadgeClass(
                                                    turnLevel
                                                  )}`}
                                                >
                                                  {turnLevel === 4 ? "مستوى 4 • طوارئ" : `مستوى ${turnLevel}`}
                                                </span>
                                              );
                                            })()}
                                            {turn.escalation_triggered && (
                                              <span className="rounded-full bg-red-100 px-2 py-0.5 text-[11px] font-bold text-red-800 dark:bg-red-950 dark:text-red-200">
                                                🚨 تصعيد طارئ
                                              </span>
                                            )}
                                            <span className="text-xs font-semibold text-slate-700 dark:text-slate-200">
                                              {turn.recommended_specialty || "—"}
                                            </span>
                                          </div>
                                          <div className="flex items-center gap-3 text-[11px] text-slate-500 dark:text-slate-400">
                                            {turnHasLatency && (
                                                <span className="font-semibold">
                                                  ⚡ {formatLatencySeconds(turn.latency_ms)}{" "}
                                                  <span dir="ltr" className="font-en font-normal text-slate-400">
                                                    ({Math.round(Number(turn.latency_ms)).toLocaleString("en-US")} ms)
                                                  </span>
                                                </span>
                                              )}
                                            <span>{formatDate(turn.created_at)}</span>
                                          </div>
                                        </div>

                                        <p className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs text-slate-800 leading-relaxed whitespace-pre-wrap dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200">
                                          {turn.scrubbed_input}
                                        </p>

                                        <div className="mt-2.5 flex flex-wrap items-center gap-2">
                                          <span className="text-[11px] font-bold text-slate-500 dark:text-slate-400">
                                            المصادر المرجعية:
                                          </span>
                                          {renderDocLinks(turnDocs)}
                                        </div>
                                      </div>
                                    );
                                  })}
                                </div>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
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
            </>
          )}
        </div>
      </div>
    </main>
  );
}
