import { useState, useRef, useEffect } from "react";
import { synthesizeVoice, fetchNearestHospitals, sendTriageSummaryEmail } from "../services/api";
import { useApp } from "../context/appContext";
import { requestBrowserLocation } from "../utils/geolocation";

const URGENCY_STYLES = {
  1: {
    label: "المستوى 1 — إحالة روتينية",
    classes:
      "border-[#16A34A] bg-emerald-50/90 text-emerald-950 dark:bg-emerald-950/35 dark:text-emerald-50",
    badgeClasses:
      "bg-emerald-100 text-emerald-900 border-emerald-300 dark:bg-emerald-900/70 dark:text-emerald-200 dark:border-emerald-700",
  },
  2: {
    label: "المستوى 2 — إحالة عاجلة",
    classes:
      "border-[#0284C7] bg-sky-50/90 text-sky-950 dark:bg-sky-950/35 dark:text-sky-50",
    badgeClasses:
      "bg-sky-100 text-sky-900 border-sky-300 dark:bg-sky-900/70 dark:text-sky-200 dark:border-sky-700",
  },
  3: {
    label: "المستوى 3 — حالة غير واضحة — راجع طبيباً الآن",
    classes:
      "border-[#EA580C] bg-orange-50/90 text-orange-950 dark:bg-orange-950/35 dark:text-orange-50",
    badgeClasses:
      "bg-orange-100 text-orange-900 border-orange-300 dark:bg-orange-900/70 dark:text-orange-200 dark:border-orange-700",
  },
  4: {
    label: "المستوى 4 — طوارئ قصوى",
    classes:
      "border-[#DC2626] bg-red-50/95 text-red-950 dark:bg-red-950/40 dark:text-red-50",
    badgeClasses:
      "bg-red-100 text-red-900 border-red-300 dark:bg-red-900/80 dark:text-red-100 dark:border-red-700",
  },
};

function getSafeUrl(value) {
  try {
    const url = new URL(value);
    if (url.protocol === "https:" || url.protocol === "http:") {
      return url.href;
    }
  } catch {
    return null;
  }
  return null;
}

function getSafeTelephone(value) {
  if (typeof value !== "string") return null;
  const numbers = value.split(/[;,]/).map((part) => part.trim()).filter(Boolean);
  if (numbers.length !== 1 || !/^\+?[\d\s().-]+$/.test(numbers[0])) {
    return null;
  }
  const normalized = numbers[0].replace(/[^\d+]/g, "");
  return normalized.replace(/\D/g, "").length >= 5
    ? `tel:${normalized}`
    : null;
}

function base64ToBlobUrl(base64, mimeType) {
  const binaryString = window.atob(base64);
  const bytes = new Uint8Array(binaryString.length);
  for (let i = 0; i < binaryString.length; i += 1) {
    bytes[i] = binaryString.charCodeAt(i);
  }
  const blob = new Blob([bytes], { type: mimeType || "audio/mpeg" });
  return URL.createObjectURL(blob);
}

const HOSPITAL_CACHE_TTL_MS = 30 * 60 * 1000;
const NON_HOSPITAL_RECOMMENDATION_RE =
  /(?:صيدلي[هة]|pharm\w*|phrmacy|farmecy|farmacy|veterinar\w*|\bvet\b|بيطر|animal\s+(?:hospital|clinic|shelter)|pet\s+(?:hospital|clinic|shop))/iu;

function getLiveHospitalsStorageKey(sessionId, cacheId) {
  return `shefa_hospitals_v3_${sessionId || "default"}_${cacheId || "default"}`;
}

function isHospitalRecommendation(hospital) {
  const searchableText = [
    hospital?.name_ar,
    hospital?.name_en,
    hospital?.type_ar,
    ...(Array.isArray(hospital?.specialties) ? hospital.specialties : []),
  ]
    .filter(Boolean)
    .join(" ");
  return !NON_HOSPITAL_RECOMMENDATION_RE.test(searchableText);
}

function readLiveHospitalsCache(storageKey, expectedLatitude = null, expectedLongitude = null) {
  if (typeof window === "undefined") return { hospitals: [] };
  try {
    const stored = window.sessionStorage.getItem(storageKey);
    if (!stored) return { hospitals: [] };
    const parsed = JSON.parse(stored);
    if (!Array.isArray(parsed?.hospitals) || parsed.hospitals.length === 0) {
      return { hospitals: [] };
    }
    if (
      typeof parsed?.fetchedAt !== "number" ||
      Date.now() - parsed.fetchedAt > HOSPITAL_CACHE_TTL_MS
    ) {
      return { hospitals: [] };
    }

    if (
      typeof expectedLatitude === "number" &&
      typeof expectedLongitude === "number" &&
      typeof parsed?.latitude === "number" &&
      typeof parsed?.longitude === "number"
    ) {
      const latDelta = Math.abs(parsed.latitude - expectedLatitude);
      const lngDelta = Math.abs(parsed.longitude - expectedLongitude);
      if (latDelta > 0.002 || lngDelta > 0.002) {
        return { hospitals: [] };
      }
    }

    return {
      hospitals: parsed.hospitals,
      latitude: parsed.latitude,
      longitude: parsed.longitude,
      fetchedAt: parsed.fetchedAt,
    };
  } catch {
    return { hospitals: [] };
  }
}

function saveLiveHospitalsCache(storageKey, hospitals, latitude, longitude) {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(
      storageKey,
      JSON.stringify({
        hospitals,
        latitude,
        longitude,
        fetchedAt: Date.now(),
      })
    );
  } catch {
    // Session storage is optional; the live result remains in React state.
  }
}

function clearLiveHospitalsCache(storageKey) {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(storageKey);
  } catch {
    // Session storage is optional; the in-memory result remains authoritative.
  }
}

export default function TriageCard({
  response,
  patientComplaint,
  prefetchedSynthesis = null,
  onSelectClarifyingQuestion,
  sessionId = null,
  hospitalCacheId = null,
  isDemo = false,
}) {
  const {
    authStatus,
    openDoctorPass,
    patientVault,
    recordSavedPass,
    savedPasses,
    updatePatientVault,
  } = useApp();
  const archiveSessionId = response?.session_id || sessionId;
  const isPassArchived = Boolean(
    archiveSessionId &&
      savedPasses.some(
        (pass) =>
          (pass.sessionId || pass.triageData?.session_id) === archiveSessionId
      )
  );
  const [isPlayingAudio, setIsPlayingAudio] = useState(false);
  const [isLoadingAudio, setIsLoadingAudio] = useState(false);
  const [audioError, setAudioError] = useState(null);
  const [summaryFeedback, setSummaryFeedback] = useState("");
  const [emailSummaryState, setEmailSummaryState] = useState("idle"); // idle | sending | sent | error
  const [emailSummaryMsg, setEmailSummaryMsg] = useState("");
  const [showFollowUp, setShowFollowUp] = useState(false);
  const [followUpNote, setFollowUpNote] = useState("");
  const [followUpRemindAt, setFollowUpRemindAt] = useState("");
  const [showFullDetailsEarly, setShowFullDetailsEarly] = useState(false);
  const storageKey = getLiveHospitalsStorageKey(
    sessionId || response?.session_id,
    hospitalCacheId
  );
  const [liveHospitalState, setLiveHospitalState] = useState(() => {
    const cache = readLiveHospitalsCache(storageKey);
    return {
      storageKey,
      hospitals: cache.hospitals,
      latitude: cache.latitude ?? null,
      longitude: cache.longitude ?? null,
      hasResult: cache.hospitals.length > 0,
    };
  });
  const liveResultMatchesLocation =
    typeof patientVault?.latitude !== "number" ||
    typeof patientVault?.longitude !== "number" ||
    (typeof liveHospitalState.latitude === "number" &&
      typeof liveHospitalState.longitude === "number" &&
      Math.abs(liveHospitalState.latitude - patientVault.latitude) <= 0.002 &&
      Math.abs(liveHospitalState.longitude - patientVault.longitude) <= 0.002);
  const hasCurrentLiveResult =
    liveHospitalState.storageKey === storageKey &&
    liveHospitalState.hasResult &&
    liveResultMatchesLocation;
  const liveHospitals = hasCurrentLiveResult
    ? liveHospitalState.hospitals.filter(isHospitalRecommendation)
    : [];
  const [isFetchingHospitals, setIsFetchingHospitals] = useState(false);
  const [geoError, setGeoError] = useState("");
  const audioRef = useRef(null);
  const objectUrlRef = useRef(null);
  const abortControllerRef = useRef(null);
  const speechSessionRef = useRef(0);

  function cleanupAudioResources() {
    speechSessionRef.current += 1;
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
      abortControllerRef.current = null;
    }
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.src = "";
      audioRef.current = null;
    }
    if (objectUrlRef.current) {
      URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = null;
    }
    if (typeof window !== "undefined" && window.speechSynthesis) {
      window.speechSynthesis.cancel();
    }
  }

  useEffect(() => {
    return () => {
      cleanupAudioResources();
    };
  }, []);

  useEffect(() => {
    const lat = patientVault?.latitude;
    const lng = patientVault?.longitude;
    const cache =
      typeof lat === "number" && typeof lng === "number"
        ? readLiveHospitalsCache(storageKey, lat, lng)
        : readLiveHospitalsCache(storageKey);
    const timeoutId = window.setTimeout(() => {
      setLiveHospitalState((current) => {
        const sameCoordinates =
          typeof lat === "number" &&
          typeof lng === "number" &&
          current.latitude === lat &&
          current.longitude === lng;
        if (
          current.storageKey === storageKey &&
          current.hasResult &&
          (typeof lat !== "number" || typeof lng !== "number" || sameCoordinates)
        ) {
          return current;
        }
        return {
          storageKey,
          hospitals: cache.hospitals,
          latitude: cache.latitude ?? null,
          longitude: cache.longitude ?? null,
          hasResult: cache.hospitals.length > 0,
        };
      });
    }, 0);
    return () => window.clearTimeout(timeoutId);
  }, [storageKey, patientVault?.latitude, patientVault?.longitude]);

  const backendHospitals = Array.isArray(response?.nearest_hospitals)
    ? response.nearest_hospitals.filter(isHospitalRecommendation)
    : [];
  const displayedHospitals =
    hasCurrentLiveResult ? liveHospitals : backendHospitals;

  useEffect(() => {
    if (!response) return;
    if (backendHospitals.length > 0) return;
    const isEligibleForAutoFetch =
      Number(response?.urgency_level) === 4 ||
      response?.escalation_triggered === true ||
      String(response?.recommended_specialty || "").includes("مستشفى");
    if (!isEligibleForAutoFetch) return;
    const lat = patientVault?.latitude;
    const lng = patientVault?.longitude;
    if (typeof lat !== "number" || typeof lng !== "number") return;
    const cached = readLiveHospitalsCache(storageKey, lat, lng);
    if (cached.hospitals.length > 0) {
      const timeoutId = window.setTimeout(() => {
        setLiveHospitalState({
          storageKey,
          hospitals: cached.hospitals,
          latitude: cached.latitude ?? lat,
          longitude: cached.longitude ?? lng,
          hasResult: true,
        });
        setIsFetchingHospitals(false);
      }, 0);
      return () => window.clearTimeout(timeoutId);
    }

    const controller = new AbortController();
    Promise.resolve()
      .then(() => {
        if (controller.signal.aborted) return null;
        setIsFetchingHospitals(true);
        return fetchNearestHospitals({
          latitude: lat,
          longitude: lng,
          limit: 3,
          specialty_hint: response?.recommended_specialty || null,
          urgency_level: Number(response?.urgency_level) || null,
          signal: controller.signal,
        });
      })
      .then((data) => {
        if (!controller.signal.aborted && Array.isArray(data?.hospitals)) {
          setGeoError(
            data.hospital_review_status === "unavailable"
              ? "تنبيه: قاعدة مراجعة المستشفيات غير متاحة حالياً؛ قد لا تنعكس آخر تغييرات التفعيل أو التعطيل."
              : ""
          );
          if (data.hospitals.length > 0) {
            setLiveHospitalState({
              storageKey,
              hospitals: data.hospitals,
              latitude: lat,
              longitude: lng,
              hasResult: true,
            });
            saveLiveHospitalsCache(storageKey, data.hospitals, lat, lng);
          } else {
            setLiveHospitalState({
              storageKey,
              hospitals: [],
              latitude: lat,
              longitude: lng,
              hasResult: true,
            });
            clearLiveHospitalsCache(storageKey);
          }
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setGeoError(
            error?.message ||
              "تعذر الاتصال بالخادم لجلب أقرب المستشفيات حالياً. حاول مرة أخرى."
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setIsFetchingHospitals(false);
      });
    return () => controller.abort();
  }, [
    response,
    backendHospitals.length,
    patientVault?.latitude,
    patientVault?.longitude,
    storageKey,
  ]);

  async function loadHospitalsForCoords(latitude, longitude) {
    updatePatientVault({ latitude, longitude });
    clearLiveHospitalsCache(storageKey);
    setLiveHospitalState({
      storageKey,
      hospitals: [],
      latitude,
      longitude,
      hasResult: true,
    });
    setGeoError("");
    setIsFetchingHospitals(true);
    try {
      const data = await fetchNearestHospitals({
        latitude,
        longitude,
        limit: 3,
        specialty_hint: response?.recommended_specialty || null,
        urgency_level: Number(response?.urgency_level) || null,
      });
      if (Array.isArray(data?.hospitals) && data.hospitals.length > 0) {
        setGeoError(
          data.hospital_review_status === "unavailable"
            ? "تنبيه: قاعدة مراجعة المستشفيات غير متاحة حالياً؛ قد لا تنعكس آخر تغييرات التفعيل أو التعطيل."
            : ""
        );
        setLiveHospitalState({
          storageKey,
          hospitals: data.hospitals,
          latitude,
          longitude,
          hasResult: true,
        });
        saveLiveHospitalsCache(storageKey, data.hospitals, latitude, longitude);
        setGeoError("");
      } else {
        setLiveHospitalState({
          storageKey,
          hospitals: [],
          latitude,
          longitude,
          hasResult: true,
        });
        clearLiveHospitalsCache(storageKey);
        setGeoError("لم نتمكن من العثور على مستشفيات قريبة حالياً. يرجى المحاولة مرة أخرى.");
      }
    } catch (err) {
      setGeoError(
        err?.message || "تعذر الاتصال بالخادم لجلب أقرب المستشفيات حالياً. حاول مرة أخرى."
      );
    } finally {
      setIsFetchingHospitals(false);
    }
  }

  async function handleLocateAndFindHospitals() {
    setGeoError("");
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setGeoError(
        "متصفحك الحالي لا يدعم خدمة تحديد الموقع الجغرافي (GPS). يرجى البحث يدوياً عن أقرب مستشفى أو الاتصال بالإسعاف (123) في حالات الطوارئ."
      );
      return;
    }
    setIsFetchingHospitals(true);
    try {
      const { latitude, longitude } = await requestBrowserLocation();
      await loadHospitalsForCoords(latitude, longitude);
    } catch (error) {
      setIsFetchingHospitals(false);
      if (error?.code === 1) {
        setGeoError(
          "تم رفض إذن الوصول للموقع الجغرافي. يرجى السماح بإذن الموقع من إعدادات المتصفح ثم الضغط مجدداً على «📍 تحديد موقعي GPS»."
        );
      } else if (error?.code === 3) {
        setGeoError(
          "انتهت مهلة تحديد موقعك عبر GPS. تأكد من تفعيل خدمة الموقع وحاول مرة أخرى."
        );
      } else {
        setGeoError(
          "تعذر تحديد موقعك الجغرافي حالياً. يرجى التأكد من تفعيل خدمة الموقع على جهازك والمحاولة مرة أخرى."
        );
      }
    }
  }

  if (!response) return null;

  const {
    session_id,
    urgency_level,
    recommended_specialty,
    rationale_ar,
    clarifying_questions = [],
    negated_red_flags = [],
    citations = [],
    disclaimer_ar,
    escalation_triggered,
    escalation_note,
    interim_self_care_tips_ar = [],
    warning_signs_ar = [],
    follow_up_guidance_ar,
  } = response;

  const redFlags =
    response.detected_red_flags || response.red_flags_detected || [];

  const isEmergency = Number(urgency_level) === 4 || escalation_triggered === true || String(recommended_specialty || "").includes("طوارئ المستشفى فوراً");
  const isGreetingTurn =
    Boolean(recommended_specialty) &&
    recommended_specialty.includes("ترحيب");
  const isConversing =
    !isEmergency &&
    !response.is_offline_fallback &&
    clarifying_questions.length > 0 &&
    !showFullDetailsEarly;

  const style = isEmergency
    ? URGENCY_STYLES[4]
    : URGENCY_STYLES[urgency_level] ?? {
        label: "تقييم مبدئي",
        classes:
          "border-slate-400 bg-white text-slate-950 dark:bg-slate-900 dark:text-slate-100",
        badgeClasses:
          "bg-slate-100 text-slate-800 border-slate-300 dark:bg-slate-800 dark:text-slate-200",
      };

  const finalDisclaimer =
    disclaimer_ar ||
    "تنبيه طبي هام: هذا التقييم مبدئي وإرشادي للتوجيه نحو التخصص الطبي المناسب فقط، ولا يُعد بديلاً عن التشخيص الطبي الاحترافي أو الفحص المباشر لدى الطبيب. في الحالات الطارئة أو الخطيرة توجه لأقرب طوارئ أو اتصل بالإسعاف (123) فوراً.";

  const nearestHospitals = displayedHospitals.filter(
    (hospital) => hospital.emergency_alternative !== true
  );
  const emergencyAlternatives = displayedHospitals.filter(
    (hospital) => hospital.emergency_alternative === true
  );

  function renderHospitalList(hospitals, startingIndex = 0) {
    return (
      <ul className="mt-3 space-y-2.5">
        {hospitals.map((hosp, index) => {
          const safeMapsUrl = getSafeUrl(hosp.maps_url);
          const safeSourceUrl = getSafeUrl(hosp.source_url);
          const safeTelephone = getSafeTelephone(hosp.phone);
          const locationDetails = [
            hosp.governorate_ar,
            hosp.address_ar,
            hosp.type_ar,
            hosp.emergency === true
              ? "وسم طوارئ مسجل في المصدر"
              : hosp.emergency === false
                ? "المصدر يذكر عدم توفر طوارئ"
                : null,
          ]
            .filter(Boolean)
            .join(" • ");
          return (
            <li
              key={hosp.id || `${startingIndex}-${index}`}
              className="flex flex-col gap-2 rounded-xl border border-slate-200/90 bg-slate-50/80 p-3 sm:flex-row sm:items-center sm:justify-between dark:border-slate-800 dark:bg-slate-800/70"
            >
              <div className="space-y-0.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-[#0D9488] text-[11px] font-black text-white">
                    {startingIndex + index + 1}
                  </span>
                  <span className="text-xs sm:text-sm font-extrabold text-slate-900 dark:text-white">
                    {hosp.name_ar}
                  </span>
                  <span className="rounded-full bg-teal-100 px-2 py-0.5 text-[11px] font-bold text-teal-900 dark:bg-teal-950 dark:text-teal-200">
                    {hosp.distance_km} كم
                  </span>
                </div>
                <p className="text-xs text-slate-600 dark:text-slate-300">
                  {locationDetails}
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {hosp.phone &&
                  (safeTelephone ? (
                    <a
                      href={safeTelephone}
                      className="font-en rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-bold text-slate-800 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200"
                    >
                      📞 {hosp.phone}
                    </a>
                  ) : (
                    <span className="font-en text-xs text-slate-600 dark:text-slate-300">
                      📞 {hosp.phone}
                    </span>
                  ))}
                {!hosp.phone && (
                  <span className="text-[11px] text-slate-500 dark:text-slate-400">
                    الهاتف غير مسجل
                  </span>
                )}
                {safeSourceUrl && (
                  <a
                    href={safeSourceUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-[11px] font-semibold text-slate-600 underline dark:text-slate-300"
                  >
                    المصدر
                  </a>
                )}
                {safeMapsUrl && (
                  <a
                    href={safeMapsUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-bold text-white hover:bg-teal-700"
                  >
                    فتح الخريطة
                  </a>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    );
  }

  function buildSpokenBodyText() {
    const parts = [];
    if (rationale_ar) {
      parts.push(rationale_ar);
    }
    if (!isEmergency && clarifying_questions.length > 0) {
      parts.push(`أسئلة توضيحية: ${clarifying_questions.join("، ")}`);
    }
    return parts.join("\n\n").trim() || "تقييم فرز طبي مبدئي";
  }

  function buildTriageSummary() {
    const nearestHospital = displayedHospitals[0];
    const hospitalDetails = nearestHospital
      ? `${nearestHospital.name_ar || nearestHospital.name_en || "اسم غير متاح"}${
          nearestHospital.distance_km != null
            ? ` (${nearestHospital.distance_km} كم تقريباً)`
            : ""
        }`
      : "لم يتم تحديد موقع أو لم تتوفر نتيجة مستشفى.";

    return [
      "ملخص تقييم مبدئي من شفاء جايد",
      `الأعراض: ${String(patientComplaint || "").trim() || "غير مذكورة"}`,
      `مستوى الخطورة: ${style.label}`,
      `التخصص/التوجيه: ${recommended_specialty || "غير محدد"}`,
      `أقرب مستشفى معروض: ${hospitalDetails}`,
      "هذا التقييم إرشادي ولا يغني عن الفحص الطبي المباشر.",
      isEmergency ? "للطوارئ اتصل بالإسعاف 123." : "",
    ]
      .filter(Boolean)
      .join("\n");
  }

  async function handleCopyTriageSummary() {
    setSummaryFeedback("");
    try {
      if (!navigator.clipboard?.writeText) {
        throw new Error("ميزة النسخ غير متاحة في هذا المتصفح.");
      }
      await navigator.clipboard.writeText(buildTriageSummary());
      setSummaryFeedback("تم نسخ ملخص الحالة.");
    } catch (error) {
      setSummaryFeedback(error?.message || "تعذر نسخ الملخص.");
    }
  }

  function handleShareTriageSummary() {
    const whatsappUrl = `https://wa.me/?text=${encodeURIComponent(
      buildTriageSummary()
    )}`;
    window.open(whatsappUrl, "_blank", "noopener,noreferrer");
    setSummaryFeedback("سيُفتح واتساب برسالة جاهزة؛ لن تُرسل إلا بعد تأكيدك هناك.");
  }

  async function handleSendSummaryEmail() {
    if (emailSummaryState === "sending") return;
    if (authStatus !== "authenticated") {
      setEmailSummaryState("error");
      setEmailSummaryMsg("سجّل الدخول أولاً لإرسال التقرير إلى بريدك الإلكتروني.");
      return;
    }
    setEmailSummaryState("sending");
    setEmailSummaryMsg("");
    try {
      const result = await sendTriageSummaryEmail({
        triage: response,
        follow_up_note: followUpNote.trim() || null,
        follow_up_remind_at: followUpRemindAt.trim() || null,
      });
      setEmailSummaryState("sent");
      setEmailSummaryMsg(result?.message || "تم إرسال نسخة من التقرير إلى بريدك الإلكتروني.");
      setShowFollowUp(false);
      setFollowUpNote("");
      setFollowUpRemindAt("");
    } catch (error) {
      setEmailSummaryState("error");
      setEmailSummaryMsg(error?.message || "تعذر إرسال التقرير. حاول مرة أخرى.");
    }
  }

  async function handleAudioPlayback() {
    if (isPlayingAudio || isLoadingAudio) {
      cleanupAudioResources();
      setIsPlayingAudio(false);
      setIsLoadingAudio(false);
      return;
    }

    setAudioError(null);
    setIsLoadingAudio(true);

    const bodyText = buildSpokenBodyText();
    const controller = new AbortController();
    abortControllerRef.current = controller;
    const audio = new Audio();
    audio.preload = "auto";
    audioRef.current = audio;
    try {
      let audioBase64;
      let mimeType;
      if (prefetchedSynthesis?.success && prefetchedSynthesis?.audio_base64) {
        audioBase64 = prefetchedSynthesis.audio_base64;
        mimeType = prefetchedSynthesis.mime_type || "audio/wav";
      } else {
        const synthResult = await synthesizeVoice({
          session_id: session_id || "client-voice",
          text: bodyText,
          include_disclaimer: true,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (!synthResult?.success || !synthResult?.audio_base64) {
          throw new Error(synthResult?.error_reason_ar || "تعذر تشغيل الصوت");
        }
        audioBase64 = synthResult.audio_base64;
        mimeType = synthResult.mime_type || "audio/mpeg";
      }

      if (controller.signal.aborted) return;
      const audioUrl = base64ToBlobUrl(audioBase64, mimeType);
      objectUrlRef.current = audioUrl;
      audio.src = audioUrl;
      const cleanupObjectUrl = () => { if (objectUrlRef.current === audioUrl) { URL.revokeObjectURL(audioUrl); objectUrlRef.current = null; } };
      audio.onplay = () => { setIsPlayingAudio(true); setIsLoadingAudio(false); };
      audio.onended = () => { cleanupObjectUrl(); setIsPlayingAudio(false); setIsLoadingAudio(false); };
      audio.onerror = () => { cleanupObjectUrl(); setIsPlayingAudio(false); setIsLoadingAudio(false); setAudioError("تعذر تشغيل الملف الصوتي في المتصفح."); };
      await audio.play();
    } catch (err) {
      if (err?.name === "AbortError" || controller.signal.aborted) { setIsLoadingAudio(false); setIsPlayingAudio(false); return; }
      if (typeof window !== "undefined" && "speechSynthesis" in window && typeof SpeechSynthesisUtterance !== "undefined") {
        try {
          window.speechSynthesis.cancel();
          const utterance = new SpeechSynthesisUtterance(bodyText);
          utterance.lang = "ar-EG";
          const voices = window.speechSynthesis.getVoices();
          const arVoice = voices.find((v) => v.lang && v.lang.toLowerCase().startsWith("ar"));
          if (arVoice) utterance.voice = arVoice;
          utterance.onstart = () => {
            setIsPlayingAudio(true);
            setIsLoadingAudio(false);
            setAudioError(null);
          };
          utterance.onend = () => {
            setIsPlayingAudio(false);
            setIsLoadingAudio(false);
          };
          utterance.onerror = () => {
            setIsPlayingAudio(false);
            setIsLoadingAudio(false);
            setAudioError("تعذر تشغيل الصوت في المتصفح حالياً، يمكنك المتابعة قراءةً.");
          };
          let started = false;
          utterance.onstart = () => {
            started = true;
            setIsPlayingAudio(true);
            setIsLoadingAudio(false);
            setAudioError(null);
          };
          window.speechSynthesis.speak(utterance);
          setTimeout(() => {
            if (!started && !window.speechSynthesis.speaking) {
              window.speechSynthesis.cancel();
              setIsPlayingAudio(false);
              setIsLoadingAudio(false);
              setAudioError("صوت المتصفح العربي غير متاح على هذا الجهاز حالياً، يمكنك المتابعة قراءةً.");
            }
          }, 1500);
          return;
        } catch {
          // Fall through to text notice
        }
      }
      setIsPlayingAudio(false);
      setIsLoadingAudio(false);
      setAudioError(err?.message || "تعذر توليد الصوت حالياً، يمكنك المتابعة قراءةً.");
    } finally {
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
    }
  }

  if (isConversing) {
    return (
      <article
        aria-label="بطاقة فرز طبي وتوضيح الأعراض"
        className="rounded-3xl border border-teal-200 bg-white p-5 shadow-xs dark:border-teal-800/70 dark:bg-slate-900"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3 dark:border-slate-800">
          <div className="flex items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-teal-50 px-3 py-1 text-xs font-extrabold text-[#0D9488] dark:bg-teal-950/70 dark:text-teal-300">
              {isGreetingTurn
                ? "👋 أهلاً بك في شفاء جايد"
                : "💬 استكمال تفاصيل الفرز الطبي"}
            </span>
            {recommended_specialty && !isGreetingTurn && (
              <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                (تخصص مبدئي: {recommended_specialty})
              </span>
            )}
          </div>
          {!isGreetingTurn && (
            <button
              type="button"
              onClick={() => setShowFullDetailsEarly(true)}
              className="text-xs font-bold text-[#4F46E5] hover:underline dark:text-indigo-300 cursor-pointer"
            >
              عرض التقييم الكامل الآن
            </button>
          )}
        </div>

        <p className="mt-3 text-sm sm:text-base leading-8 text-slate-800 dark:text-slate-100">
          {rationale_ar}
        </p>

        {interim_self_care_tips_ar.length > 0 || warning_signs_ar.length > 0 || follow_up_guidance_ar ? (
          <div className="mt-4 rounded-2xl border border-teal-100 bg-teal-50/60 p-4 dark:border-teal-900/60 dark:bg-teal-950/30">
            {interim_self_care_tips_ar.length > 0 && (
              <>
                <h3 className="text-xs sm:text-sm font-extrabold text-teal-950 dark:text-teal-200">
                  🛡️ إرشادات أمان مؤقتة لحين زيارة الطبيب
                </h3>
                <ul className="mt-2 space-y-1.5 text-sm text-slate-800 dark:text-slate-200 list-disc pl-4">
                  {interim_self_care_tips_ar.map((tip, index) => (
                    <li key={`self-care-${index}`}>{tip}</li>
                  ))}
                </ul>
              </>
            )}
            {warning_signs_ar.length > 0 && (
              <>
                <h3 className="text-xs sm:text-sm font-extrabold text-red-950 dark:text-red-200 mt-3">
                  🚨 علامات خطر تستدعي التوجه للطوارئ فوراً
                </h3>
                <ul className="mt-2 space-y-1.5 text-sm text-slate-800 dark:text-slate-200 list-disc pl-4">
                  {warning_signs_ar.map((sign, index) => (
                    <li key={`warning-${index}`}>{sign}</li>
                  ))}
                </ul>
              </>
            )}
            {follow_up_guidance_ar && (
              <p className="mt-3 text-sm text-slate-700 dark:text-slate-300 italic">
                {follow_up_guidance_ar}
              </p>
            )}
          </div>
        ) : null}

        <div className="mt-4 rounded-2xl border border-indigo-100 bg-indigo-50/50 p-4 dark:border-indigo-900/60 dark:bg-indigo-950/30">
          <h3 className="text-xs sm:text-sm font-extrabold text-indigo-950 dark:text-indigo-200">
            🩺 أسئلة سريعة لمساعدتك في توضيح حالتك:
          </h3>
          <div className="mt-2.5 flex flex-col gap-2">
            {clarifying_questions.map((question, index) => (
              <div key={`${index}-${question}`}>
                {onSelectClarifyingQuestion ? (
                  <button
                    type="button"
                    onClick={() => onSelectClarifyingQuestion(question)}
                    className="w-full rounded-xl border border-indigo-200/80 bg-white px-3.5 py-2 text-start text-xs sm:text-sm font-semibold text-slate-800 transition-colors hover:border-[#0D9488] hover:bg-teal-50/50 dark:border-indigo-800/70 dark:bg-slate-900 dark:text-slate-200 dark:hover:border-teal-600 cursor-pointer"
                  >
                    • {question}
                  </button>
                ) : (
                  <span className="text-xs sm:text-sm">• {question}</span>
                )}
              </div>
            ))}
          </div>
          <p className="mt-2.5 text-[11px] text-slate-500 dark:text-slate-400">
            يمكنك الضغط على أي سؤال لإدراجه أو كتابة ردك مباشرة في المحادثة.
          </p>
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            onClick={handleAudioPlayback}
            className="inline-flex items-center gap-2 rounded-xl border border-indigo-200 bg-white px-3.5 py-1.5 text-xs font-bold text-[#4F46E5] hover:bg-indigo-50 dark:border-indigo-800 dark:bg-slate-900 dark:text-indigo-300 cursor-pointer"
          >
            {isLoadingAudio
              ? "⏳ جاري تجهيز الصوت..."
              : isPlayingAudio
              ? "⏹ إيقاف الصوت"
              : "🔊 استماع للتوجيه الصوتي"}
          </button>
          <span className="text-[11px] text-slate-400">
            توجيه إرشادي أولي وليس تشخيصاً طبياً نهائياً
          </span>
        </div>
        {audioError && (
          <p className="mt-2 text-xs font-medium text-amber-700 dark:text-amber-300" role="alert">
            {audioError}
          </p>
        )}
      </article>
    );
  }

  return (
    <article
      aria-label={`نتيجة الفرز: ${style.label}`}
      className={`rounded-3xl border-2 p-5 sm:p-6 shadow-sm transition-all ${style.classes}`}
    >
      {/* Top Badge + Back Button + Session ID */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-current/15 pb-3">
        <div className="flex flex-wrap items-center gap-2">
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-0.5 text-xs font-extrabold ${style.badgeClasses}`}
          >
            {isEmergency ? "🚨" : "🩺"}
            <span>{style.label}</span>
          </span>
          {showFullDetailsEarly && !isEmergency && clarifying_questions.length > 0 && (
            <button
              type="button"
              onClick={() => setShowFullDetailsEarly(false)}
              className="rounded-full border border-current/25 bg-white/85 px-3 py-0.5 text-xs font-bold hover:bg-white dark:bg-slate-900/85 dark:hover:bg-slate-900 cursor-pointer"
            >
              ↩ الرجوع للوضع المختصر والأسئلة
            </button>
          )}
          {!isDemo &&
            archiveSessionId &&
            (isPassArchived ? (
              <span className="inline-flex items-center gap-1.5 rounded-full border border-emerald-300 bg-emerald-50 px-3 py-1 text-xs font-bold text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-200">
                ✓ محفوظة في الأرشيف
              </span>
            ) : (
              (authStatus === "guest" || authStatus === "authenticated") && (
                <button
                  type="button"
                  onClick={() =>
                    recordSavedPass({
                      triageData: response,
                      patientComplaint,
                      sessionId: archiveSessionId,
                      dedupeBySessionId: true,
                    })
                  }
                  className="rounded-full border border-teal-300 bg-white/85 px-3 py-1 text-xs font-bold text-[#0D9488] transition-colors hover:bg-teal-50 dark:border-teal-800 dark:bg-slate-900/85 dark:text-teal-300 dark:hover:bg-teal-950/50 cursor-pointer"
                >
                  + حفظ في الأرشيف
                </button>
              )
            ))}
        </div>
        {session_id && (
          <span className="font-en text-xs opacity-70" dir="ltr">
            {session_id}
          </span>
        )}
      </div>

      {/* Specialty & Rationale */}
      <h2 className={`mt-3 font-black ${isEmergency ? "text-2xl" : "text-xl"}`}>
        {recommended_specialty}
      </h2>
      <p className="mt-2.5 text-sm sm:text-base leading-8">{rationale_ar}</p>

      {interim_self_care_tips_ar.length > 0 || warning_signs_ar.length > 0 || follow_up_guidance_ar ? (
        <div className="mt-4 rounded-2xl border border-teal-100 bg-teal-50/60 p-4 dark:border-teal-900/60 dark:bg-teal-950/30">
          {interim_self_care_tips_ar.length > 0 && (
            <>
              <h3 className="text-xs sm:text-sm font-extrabold text-teal-950 dark:text-teal-200">
                🛡️ إرشادات أمان مؤقتة لحين زيارة الطبيب
              </h3>
              <ul className="mt-2 space-y-1.5 text-sm text-slate-800 dark:text-slate-200 list-disc pl-4">
                {interim_self_care_tips_ar.map((tip, index) => (
                  <li key={`self-care-${index}`}>{tip}</li>
                ))}
              </ul>
            </>
          )}
          {warning_signs_ar.length > 0 && (
            <>
              <h3 className="text-xs sm:text-sm font-extrabold text-red-950 dark:text-red-200 mt-3">
                🚨 علامات خطر تستدعي التوجه للطوارئ فوراً
              </h3>
              <ul className="mt-2 space-y-1.5 text-sm text-slate-800 dark:text-slate-200 list-disc pl-4">
                {warning_signs_ar.map((sign, index) => (
                  <li key={`warning-${index}`}>{sign}</li>
                ))}
              </ul>
            </>
          )}
          {follow_up_guidance_ar && (
            <p className="mt-3 text-sm text-slate-700 dark:text-slate-300 italic">
              {follow_up_guidance_ar}
            </p>
          )}
        </div>
      ) : null}

      {/* Level 4 Emergency Callout with clickable tel:123 */}
      {isEmergency && (
        <div className="mt-4 rounded-2xl border border-red-300 bg-red-100/90 p-4 text-red-950 dark:border-red-800 dark:bg-red-900/50 dark:text-red-50">
          <p className="text-sm sm:text-base font-extrabold leading-7">
            🚨{" "}
            {escalation_note ||
              "يرجى التوجه فوراً لأقرب قسم طوارئ أو الاتصال بالإسعاف:"}{" "}
            <a
              href="tel:123"
              className="font-en inline-flex items-center gap-1 rounded-lg bg-red-700 px-2.5 py-0.5 text-sm font-black text-white underline-offset-2 hover:bg-red-800"
            >
              📞 123
            </a>
          </p>
        </div>
      )}

      {/* Nearest 3 Hospitals Recommendation Card (GPS-powered) */}
      {!String(recommended_specialty || "").includes("خارج النطاق الطبي") && (
        <div className="mt-4 rounded-2xl border border-teal-300/80 bg-white/90 p-4 shadow-xs dark:border-teal-800/70 dark:bg-slate-900/85">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-xs sm:text-sm font-extrabold text-slate-900 dark:text-white">
              {Number(urgency_level) === 4
                ? "🏥 أقرب 3 مستشفيات مناسبة حسب المسافة:"
                : "🏥 أقرب 3 مستشفيات مناسبة حسب موقعك:"}
            </h3>
            <button
              type="button"
              onClick={handleLocateAndFindHospitals}
              disabled={isFetchingHospitals}
              className="rounded-lg border border-teal-300 bg-teal-50 px-2.5 py-1 text-[11px] font-bold text-[#0D9488] hover:bg-teal-100 dark:border-teal-700 dark:bg-teal-950 dark:text-teal-300 cursor-pointer disabled:opacity-50"
            >
              {isFetchingHospitals ? "جاري التحديد..." : "📍 تحديد موقعي GPS"}
            </button>
          </div>

          {displayedHospitals.length > 0 && (
            <p className="mt-2 text-[10px] leading-5 text-slate-500 dark:text-slate-400">
              {hasCurrentLiveResult
                ? "هذه النتائج محفوظة من آخر بحث GPS لهذا التقييم."
                : "هذه النتائج محفوظة مع التقييم الأصلي؛ اضغط «تحديد موقعي GPS» لإعادة حسابها لموقعك الحالي."}
            </p>
          )}

          {geoError && (
            <p
              role="alert"
              className="mt-2.5 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-900 dark:border-amber-800/70 dark:bg-amber-950/50 dark:text-amber-200"
            >
              {geoError}
            </p>
          )}

          {displayedHospitals.length > 0 ? (
            <>
              {nearestHospitals.length > 0 && renderHospitalList(nearestHospitals)}
              {emergencyAlternatives.length > 0 && (
                <div className="mt-4 border-t border-dashed border-red-200 pt-3 dark:border-red-900/70">
                  <h4 className="text-xs font-extrabold text-red-800 dark:text-red-200">
                    🚑 بدائل طوارئ إضافية قريبة (حسب وسم المصدر):
                  </h4>
                  <p className="mt-1 text-[10px] leading-5 text-slate-500 dark:text-slate-400">
                    وسم الطوارئ لا يضمن توافر الخدمة حالياً؛ اتصل بالإسعاف (123) عند الحاجة.
                  </p>
                  {renderHospitalList(emergencyAlternatives, nearestHospitals.length)}
                </div>
              )}
            </>
          ) : (
            <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">
              {isFetchingHospitals
                ? "جاري البحث عن المستشفيات المناسبة لموقعك..."
                : typeof patientVault?.latitude === "number" &&
                    typeof patientVault?.longitude === "number"
                  ? "لم يعثر مصدر البيانات على مستشفى مناسب بالمعلومات المتاحة. في الطوارئ اتصل بالإسعاف (123) أو توجه لأقرب طوارئ."
                  : "لم يتم تحديد موقع GPS بعد؛ اضغط على الزر لعرض أقرب 3 مستشفيات قريبة منك."}
            </p>
          )}
          {displayedHospitals.length > 0 && (
            <p className="mt-3 text-[10px] leading-5 text-slate-500 dark:text-slate-400">
              البيانات من © OpenStreetMap contributors، وهي بيانات مجتمعية قد
              تكون ناقصة أو غير محدثة. لا يظهر الهاتف أو توفر الطوارئ إلا إذا
              سُجّل في المصدر. المسافة تقريبية بخط مستقيم وليست مسافة الطريق.{" "}
              <a
                href="https://www.openstreetmap.org/copyright"
                target="_blank"
                rel="noopener noreferrer"
                className="underline"
              >
                الترخيص والمصدر
              </a>
            </p>
          )}
        </div>
      )}

      {/* Detected Red Flags */}
      {isEmergency && redFlags.length > 0 && (
        <div className="mt-4">
          <h3 className="text-xs sm:text-sm font-extrabold text-red-900 dark:text-red-200">
            علامات خطورة مرصودة (Red Flags):
          </h3>
          <div className="mt-2 flex flex-wrap gap-2">
            {redFlags.map((flag, idx) => (
              <span
                key={`${idx}-${flag}`}
                className="inline-flex items-center rounded-full bg-red-200/90 px-3 py-1 text-xs font-bold text-red-950 dark:bg-red-900/80 dark:text-red-100"
              >
                ⚠️ {flag}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Negated Red Flags */}
      {negated_red_flags.length > 0 && (
        <div className="mt-4">
          <h3 className="text-xs sm:text-sm font-bold opacity-85">
            أعراض خطورة تم نفيها:
          </h3>
          <div className="mt-2 flex flex-wrap gap-2">
            {negated_red_flags.map((flag, idx) => (
              <span
                key={`${idx}-${flag}`}
                className="inline-flex items-center rounded-lg border border-current/15 bg-white/75 px-2.5 py-1 text-xs font-semibold text-slate-800 dark:bg-slate-900/70 dark:text-slate-200"
              >
                ✓ {flag}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Clarifying Questions */}
      {!isEmergency && clarifying_questions.length > 0 && (
        <div className="mt-4 rounded-2xl border border-current/15 bg-white/70 p-4 dark:bg-slate-900/60">
          <h3 className="font-extrabold text-xs sm:text-sm">
            أسئلة توضيحية إضافية (لتدقيق التقييم):
          </h3>
          <ul className="mt-2.5 space-y-1.5 text-xs sm:text-sm">
            {clarifying_questions.map((question, index) => (
              <li key={`${index}-${question}`}>
                {onSelectClarifyingQuestion ? (
                  <button
                    type="button"
                    onClick={() => onSelectClarifyingQuestion(question)}
                    className="text-start font-medium hover:underline cursor-pointer"
                  >
                    • {question}
                  </button>
                ) : (
                  <span>• {question}</span>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Evidence-Based Citations */}
      {citations.length > 0 && (
        <div className="mt-4">
          <h3 className="font-extrabold text-xs sm:text-sm">
            مصادر طبية مرجعية:
          </h3>
          <ul className="mt-2 space-y-2">
            {citations.map((citation, index) => {
              const href = getSafeUrl(citation.url);
              return (
                <li
                  key={`${citation.doc_id || index}-${index}`}
                  className="rounded-xl border border-current/10 bg-white/85 p-3 shadow-xs dark:bg-slate-900/75"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    {href ? (
                      <a
                        href={href}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="font-en text-xs sm:text-sm font-bold underline underline-offset-4 hover:no-underline text-[#0284C7] dark:text-sky-300"
                      >
                        <bdi>{citation.title}</bdi>
                      </a>
                    ) : (
                      <span className="font-en text-xs sm:text-sm font-bold">
                        <bdi>{citation.title}</bdi>
                      </span>
                    )}
                    <span className="font-en inline-block rounded-md bg-slate-200 px-2 py-0.5 text-[11px] font-bold text-slate-800 dark:bg-slate-800 dark:text-slate-200">
                      {citation.source}
                    </span>
                  </div>
                  {citation.snippet && (
                    <p className="font-en mt-1.5 text-xs leading-5 opacity-80">
                      <bdi>{citation.snippet}</bdi>
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Action Buttons */}
      <div className="mt-5 flex flex-wrap items-center gap-3 border-t border-current/15 pt-4">
        <button
          type="button"
          onClick={handleAudioPlayback}
          className="inline-flex items-center gap-2 rounded-xl border border-indigo-200 bg-white px-4 py-2 text-xs sm:text-sm font-bold text-[#4F46E5] shadow-xs hover:bg-indigo-50 dark:border-indigo-800 dark:bg-slate-900 dark:text-indigo-300 dark:hover:bg-indigo-950/60 transition-colors cursor-pointer"
        >
          {isLoadingAudio ? (
            <span>⏳ جاري تجهيز الصوت...</span>
          ) : isPlayingAudio ? (
            <>
              <span className="h-2.5 w-2.5 rounded-full bg-red-600 animate-ping" />
              <span>⏹ إيقاف الصوت</span>
            </>
          ) : (
            <span>🔊 استماع للتوجيه الصوتي</span>
          )}
        </button>

        <button
          type="button"
          onClick={() => openDoctorPass(response, patientComplaint)}
          className="inline-flex items-center gap-2 rounded-xl bg-[#0D9488] px-4 py-2 text-xs sm:text-sm font-bold text-white shadow-xs hover:bg-teal-700 transition-colors cursor-pointer"
        >
          <span>📄 تجهيز بطاقة عرض للطبيب (PDF)</span>
        </button>

        <button
          type="button"
          onClick={handleCopyTriageSummary}
          className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2 text-xs sm:text-sm font-bold text-slate-700 shadow-xs hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          <span>📋 نسخ ملخص الحالة</span>
        </button>

        <button
          type="button"
          onClick={handleShareTriageSummary}
          className="inline-flex items-center gap-2 rounded-xl border border-green-300 bg-green-50 px-4 py-2 text-xs sm:text-sm font-bold text-green-800 shadow-xs hover:bg-green-100 dark:border-green-800 dark:bg-green-950/40 dark:text-green-200 dark:hover:bg-green-950/70 transition-colors cursor-pointer"
        >
          <span>💬 مشاركة عبر واتساب</span>
        </button>

        <button
          type="button"
          onClick={() => {
            setShowFollowUp((prev) => !prev);
            setEmailSummaryMsg("");
          }}
          className="inline-flex items-center gap-2 rounded-xl border border-slate-300 bg-white px-4 py-2 text-xs sm:text-sm font-bold text-slate-700 shadow-xs hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors cursor-pointer"
        >
          <span>📧 إرسال نسخة من التقرير وتذكير المتابعة إلى بريدي الإلكتروني</span>
        </button>

        {showFollowUp && (
          <div className="w-full space-y-3 rounded-2xl border border-slate-200 bg-white/90 p-4 dark:border-slate-700 dark:bg-slate-900/80">
            <div>
              <label htmlFor="follow-up-note" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                ملاحظة المتابعة (اختياري)
              </label>
              <input
                id="follow-up-note"
                className="w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                value={followUpNote}
                onChange={(e) => setFollowUpNote(e.target.value)}
                maxLength={500}
                placeholder="مثال: أعد المتابعة بعد يومين إن استمرت الأعراض"
              />
            </div>
            <div>
              <label htmlFor="follow-up-date" className="mb-1.5 block text-xs font-bold text-slate-700 dark:text-slate-300">
                موعد تذكير المتابعة (اختياري)
              </label>
              <input
                id="follow-up-date"
                type="date"
                className="w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm text-slate-900 outline-none transition focus:border-[#0D9488] focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-800 dark:text-white font-en"
                value={followUpRemindAt}
                onChange={(e) => setFollowUpRemindAt(e.target.value)}
              />
            </div>
            <button
              type="button"
              onClick={handleSendSummaryEmail}
              disabled={emailSummaryState === "sending"}
              className="w-full rounded-2xl bg-[#0D9488] px-5 py-3 text-sm font-bold text-white shadow-sm transition-colors hover:bg-teal-700 disabled:cursor-not-allowed disabled:opacity-60 cursor-pointer"
            >
              {emailSummaryState === "sending" ? "جاري الإرسال..." : "تأكيد الإرسال إلى بريدي"}
            </button>
            {emailSummaryMsg && (
              <p
                role="status"
                aria-live="polite"
                className={`text-xs font-medium ${
                  emailSummaryState === "error"
                    ? "text-rose-600 dark:text-rose-300"
                    : "text-teal-700 dark:text-teal-300"
                }`}
              >
                {emailSummaryMsg}
              </p>
            )}
          </div>
        )}

        {showFullDetailsEarly && !isEmergency && clarifying_questions.length > 0 && (
          <button
            type="button"
            onClick={() => setShowFullDetailsEarly(false)}
            className="inline-flex items-center gap-2 rounded-xl border border-current/25 bg-white/85 px-4 py-2 text-xs sm:text-sm font-bold hover:bg-white dark:bg-slate-900/85 dark:hover:bg-slate-900 transition-colors cursor-pointer"
          >
            <span>↩ الرجوع للوضع المختصر والأسئلة</span>
          </button>
        )}
      </div>
      {summaryFeedback && (
        <p
          className="mt-2 text-xs font-medium text-slate-600 dark:text-slate-300"
          role="status"
          aria-live="polite"
        >
          {summaryFeedback}
        </p>
      )}
      {audioError && (
        <p className="mt-2 text-xs font-medium text-amber-700 dark:text-amber-300" role="alert">
          {audioError}
        </p>
      )}

      {/* Persistent Per-Card Medical Disclaimer */}
      <p className="mt-4 border-t border-current/15 pt-3 text-xs leading-6 opacity-85">
        {finalDisclaimer}
      </p>
    </article>
  );
}
