import { useState, useRef, useEffect, useCallback } from "react";
import { Link, useSearchParams } from "react-router";
import TriageCard from "./TriageCard";
import { mockResponses } from "../data/mockResponses";
import { useApp } from "../context/appContext";
import {
  sendTriageRequest,
  sendVoiceTriage,
  SAFE_FALLBACK_RESPONSE,
} from "../services/api";

const SUGGESTION_CHIPS = [
  {
    label: "🚨 ألم شديد في الصدر",
    text: "عندي وجع جامد ومفاجئ في صدري مسمع في كتفي الشمال مع عرق بارد ونهجان",
  },
  {
    label: "🔥 حرقان معدة وصعوبة بلع",
    text: "عندي حرقان شديد في فم المعدة مع ارتجاع مستمر وصعوبة في البلع بقالي يومين",
  },
  {
    label: "🦴 ألم في الركبة مع المشي",
    text: "عندي ألم خفيف في مفصل الركبة اليمين بيزيد مع المشي الطويل وطلوع السلم",
  },
  {
    label: "🤒 سخونية وكحة مستمرة",
    text: "عندي سخونية وكحة مستمرة بقالي أسبوع مع تكسير في الجسم",
  },
];

function getAudioExtension(mimeType) {
  const normalized = String(mimeType || "audio/webm").toLowerCase();
  if (normalized.includes("mp4") || normalized.includes("m4a")) return "mp4";
  if (normalized.includes("ogg")) return "ogg";
  if (normalized.includes("wav")) return "wav";
  if (normalized.includes("mpeg") || normalized.includes("mp3")) return "mp3";
  return "webm";
}

const SESSION_DRAFT_PREFIX = "shefaguide_draft_v1:";

function readSessionDraft(sessionId) {
  if (typeof window === "undefined" || !sessionId) return "";
  try {
    return window.localStorage.getItem(`${SESSION_DRAFT_PREFIX}${sessionId}`) || "";
  } catch {
    return "";
  }
}

function writeSessionDraft(sessionId, text) {
  if (typeof window === "undefined" || !sessionId) return;
  try {
    const key = `${SESSION_DRAFT_PREFIX}${sessionId}`;
    if (text && text.trim()) {
      window.localStorage.setItem(key, text);
    } else {
      window.localStorage.removeItem(key);
    }
  } catch {
    // Ignore storage errors on restricted mobile browsers.
  }
}

function clearSessionDraft(sessionId) {
  if (typeof window === "undefined" || !sessionId) return;
  try {
    window.localStorage.removeItem(`${SESSION_DRAFT_PREFIX}${sessionId}`);
  } catch {
    // Ignore storage errors.
  }
}

function joinTranscriptParts(...parts) {
  return parts
    .map((part) => String(part || "").trim())
    .filter(Boolean)
    .join(" ")
    .slice(0, 1500);
}

export default function ChatInterface() {
  const {
    sessions,
    activeSession,
    activeSessionId,
    authStatus,
    workspaceSyncStatus,
    workspaceSyncError,
    createNewSession,
    deleteSession,
    renameSession,
    selectSession,
    appendMessageToSession,
    updateMessageInSession,
    recordSavedPass,
    patientVault,
    patientProfilePayload,
    savedPasses,
  } = useApp();

  const [searchParams, setSearchParams] = useSearchParams();
  const [input, setInput] = useState(() => readSessionDraft(activeSessionId));
  const [isLoading, setIsLoading] = useState(false);
  const [networkError, setNetworkError] = useState(null);
  const [isSidebarOpen, setIsSidebarOpen] = useState(true);
  const [isMobileSidebarOpen, setIsMobileSidebarOpen] = useState(false);
  const [sessionActionsId, setSessionActionsId] = useState(null);
  const [renamingSessionId, setRenamingSessionId] = useState(null);
  const [sessionTitleDraft, setSessionTitleDraft] = useState("");

  // Audio recording state
  const [isRecording, setIsRecording] = useState(false);
  const [recordingSeconds, setRecordingSeconds] = useState(0);
  const [audioError, setAudioError] = useState(null);
  const [voiceSupportNotice, setVoiceSupportNotice] = useState(null);
  const [interimTranscript, setInterimTranscript] = useState("");
  const [hasVoiceDraft, setHasVoiceDraft] = useState(false);

  // Optional dev mock preview toggle
  const [isDemoMode, setIsDemoMode] = useState(false);
  const [selectedCase, setSelectedCase] = useState("0");

  const mediaRecorderRef = useRef(null);
  const mediaStreamRef = useRef(null);
  const recordingControlRef = useRef(null);
  const recordingRequestIdRef = useRef(0);
  const recognitionRef = useRef(null);
  const isRecordingRef = useRef(false);
  const voiceBaseTextRef = useRef("");
  const voiceFinalTextRef = useRef("");
  const liveTranscriptRef = useRef("");
  const recordingTimerRef = useRef(null);
  const chatScrollAnchorRef = useRef(null);
  const textareaRef = useRef(null);
  const abortControllerRef = useRef(null);
  const activeSessionIdRef = useRef(activeSessionId);
  const sessionActionsRef = useRef(null);

  const resizeTextarea = useCallback(() => {
    if (!textareaRef.current) return;
    textareaRef.current.style.height = "auto";
    textareaRef.current.style.height = `${Math.min(
      textareaRef.current.scrollHeight,
      140
    )}px`;
  }, []);

  useEffect(() => {
    activeSessionIdRef.current = activeSessionId;
  }, [activeSessionId]);

  useEffect(() => {
    if (!activeSessionId) return;
    if (searchParams.get("session") !== activeSessionId) {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.set("session", activeSessionId);
      setSearchParams(nextParams, { replace: true });
    }
  }, [activeSessionId, searchParams, setSearchParams]);

  const [trackedSessionId, setTrackedSessionId] = useState(activeSessionId);

  if (trackedSessionId !== activeSessionId) {
    const restoredDraft = readSessionDraft(activeSessionId);
    setTrackedSessionId(activeSessionId);
    setInput(restoredDraft);
    setInterimTranscript("");
  }

  useEffect(() => {
    const restoredDraft = readSessionDraft(activeSessionId);
    liveTranscriptRef.current = restoredDraft;
    voiceBaseTextRef.current = restoredDraft;
    voiceFinalTextRef.current = "";
    window.requestAnimationFrame(resizeTextarea);
  }, [activeSessionId, resizeTextarea]);

  useEffect(() => {
    resizeTextarea();
  }, [input, resizeTextarea]);

  useEffect(() => {
    if (!sessionActionsId) return undefined;

    function handleOutsidePointerDown(event) {
      if (!sessionActionsRef.current?.contains(event.target)) {
        setSessionActionsId(null);
      }
    }

    function handleGlobalKeyDown(event) {
      if (event.key === "Escape") setSessionActionsId(null);
    }

    document.addEventListener("pointerdown", handleOutsidePointerDown);
    document.addEventListener("keydown", handleGlobalKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handleOutsidePointerDown);
      document.removeEventListener("keydown", handleGlobalKeyDown);
    };
  }, [sessionActionsId]);

  const messages = activeSession?.messages || [];

  useEffect(() => {
    chatScrollAnchorRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, isLoading]);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
      if (recordingTimerRef.current) clearInterval(recordingTimerRef.current);
      if (recognitionRef.current) {
        try {
          recognitionRef.current.stop();
        } catch {
          // Recognition may already have stopped.
        }
      }
      if (
        mediaRecorderRef.current &&
        mediaRecorderRef.current.state !== "inactive"
      ) {
        recordingControlRef.current && (recordingControlRef.current.action = "discard");
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // The stream tracks below are still stopped during unmount.
        }
      }
      mediaStreamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  // Auto-expand textarea height up to 140px
  function handleInputChange(event) {
    const val = event.target.value;
    setInput(val);
    writeSessionDraft(activeSessionId, val);
    if (hasVoiceDraft) {
      liveTranscriptRef.current = val;
      voiceBaseTextRef.current = val;
      voiceFinalTextRef.current = "";
    }
    resizeTextarea();
  }

  function handleNewSession() {
    discardVoiceRecording({ clearInput: false });
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    const nextId = createNewSession();
    setInput(readSessionDraft(nextId));
    setIsLoading(false);
    setNetworkError(null);
    setAudioError(null);
    setVoiceSupportNotice(null);
    setSessionActionsId(null);
    setRenamingSessionId(null);
    setIsMobileSidebarOpen(false);
    resizeTextarea();
  }

  function handleSelectSession(sessionId) {
    discardVoiceRecording({ clearInput: false });
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setIsLoading(false);
    setNetworkError(null);
    setAudioError(null);
    setVoiceSupportNotice(null);
    setSessionActionsId(null);
    setIsMobileSidebarOpen(false);
    selectSession(sessionId);
  }

  function beginRenameSession(sessionId, sessionTitle) {
    setSessionTitleDraft(sessionTitle);
    setRenamingSessionId(sessionId);
    setSessionActionsId(null);
  }

  function cancelRenameSession() {
    setRenamingSessionId(null);
    setSessionTitleDraft("");
  }

  function saveSessionRename(event, sessionId) {
    event.preventDefault();
    const result = renameSession(sessionId, sessionTitleDraft);
    if (!result.renamed) {
      setNetworkError("اكتب اسماً صالحاً للمحادثة قبل الحفظ.");
      return;
    }
    cancelRenameSession();
  }

  function handleDeleteSession(sessionId, sessionTitle) {
    setSessionActionsId(null);
    const lastSessionNotice =
      sessions.length === 1 ? " ستظهر جلسة فارغة جديدة تلقائيًا." : "";
    const confirmed = window.confirm(
      `هل تريد حذف "${sessionTitle}"؟ سيتم حذف رسائل الجلسة وبطاقات الفرز المرتبطة بها من هذا المتصفح. لا يمكن التراجع عن ذلك.${lastSessionNotice}`
    );
    if (!confirmed) return;

    const isActiveSession = sessionId === activeSessionId;
    if (isActiveSession) {
      discardVoiceRecording({ clearInput: true });
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
      setIsLoading(false);
      setNetworkError(null);
      setAudioError(null);
    }

    const result = deleteSession(sessionId);
    clearSessionDraft(sessionId);
    if (result.deleted && !result.persisted) {
      setNetworkError("تم تحديث المحادثة محلياً، لكن تعذر حفظ التغيير.");
    }
  }

  async function submitTriageText(rawText) {
    const text = (rawText || "").trim();
    if (!text || isLoading) return;

    if (hasVoiceDraft || isRecording) {
      discardVoiceRecording();
    }

    const targetSessionId = activeSessionId;
    const priorMessages =
      sessions.find((sess) => sess.id === targetSessionId)?.messages || [];
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setNetworkError(null);
    setAudioError(null);

    const userMessage = {
      id: crypto.randomUUID(),
      role: "user",
      text,
      time: new Date().toLocaleTimeString("ar-EG", {
        hour: "2-digit",
        minute: "2-digit",
      }),
    };

    appendMessageToSession(targetSessionId, userMessage, text);
    clearSessionDraft(targetSessionId);
    setInput("");
    liveTranscriptRef.current = "";
    voiceBaseTextRef.current = "";
    voiceFinalTextRef.current = "";
    setInterimTranscript("");
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
    setIsLoading(true);

    try {
      const response = await sendTriageRequest({
        session_id: targetSessionId,
        user_input: text,
        input_mode: "text",
        patient_profile: patientProfilePayload,
        signal: controller.signal,
      });

      if (controller.signal.aborted || activeSessionIdRef.current !== targetSessionId) return;

      const assistantMessage = {
        id: crypto.randomUUID(),
        role: "assistant",
        data: response,
        originalInput: text,
      };
      appendMessageToSession(targetSessionId, assistantMessage);
      const isFinalTurn =
        response?.urgency_level === 4 ||
        response?.escalation_triggered === true ||
        !response?.clarifying_questions?.length;
      if (isFinalTurn) {
        recordSavedPass({
          triageData: response,
          patientComplaint: text,
          chatHistory: [...priorMessages, userMessage, assistantMessage],
          sessionId: targetSessionId,
        });
      }
    } catch (err) {
      if (err?.name === "AbortError" || controller.signal.aborted) return;
      if (activeSessionIdRef.current !== targetSessionId) return;

      console.warn("Triage live connection error:", err);
      setNetworkError(
        "تعذر الاتصال بالخادم حالياً — تم عرض التوجيه الطبي الآمن كبديل فوري."
      );

      const fallbackData = {
        ...SAFE_FALLBACK_RESPONSE,
        session_id: targetSessionId,
      };

      const fallbackMessage = {
        id: crypto.randomUUID(),
        role: "assistant",
        data: fallbackData,
        isFallback: true,
        originalInput: text,
      };
      appendMessageToSession(targetSessionId, fallbackMessage);
      recordSavedPass({
        triageData: fallbackData,
        patientComplaint: text,
        chatHistory: [...priorMessages, userMessage, fallbackMessage],
        sessionId: targetSessionId,
      });
    } finally {
      if (
        abortControllerRef.current === controller &&
        activeSessionIdRef.current === targetSessionId
      ) {
        setIsLoading(false);
        abortControllerRef.current = null;
      }
    }
  }

  function handleSubmit(event) {
    event?.preventDefault();
    submitTriageText(input);
  }

  function handleKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      submitTriageText(input);
    }
  }

  function clearRecordingTimer() {
    if (recordingTimerRef.current) {
      clearInterval(recordingTimerRef.current);
      recordingTimerRef.current = null;
    }
  }

  function stopBrowserRecognition() {
    isRecordingRef.current = false;
    setInterimTranscript("");
    if (recognitionRef.current) {
      const activeRecognition = recognitionRef.current;
      recognitionRef.current = null;
      try {
        activeRecognition.stop();
      } catch {
        // Recognition may already have stopped.
      }
    }
  }

  function startBrowserRecognition(baseText) {
    const SpeechRecognition =
      window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      setVoiceSupportNotice(
        "التحويل الفوري للنص غير مدعوم في هذا المتصفح؛ يتم تسجيل الصوت لإرساله للمعالجة."
      );
      return;
    }

    voiceBaseTextRef.current = String(baseText || "").trim();
    voiceFinalTextRef.current = "";
    setInterimTranscript("");
    setVoiceSupportNotice(null);

    const launchRecognition = () => {
      try {
        const recognition = new SpeechRecognition();
        recognition.lang = "ar-EG";
        recognition.continuous = true;
        recognition.interimResults = true;
        recognition.maxAlternatives = 1;

        recognition.onresult = (event) => {
          if (recognitionRef.current !== recognition) return;
          const startIndex =
            typeof event.resultIndex === "number" ? event.resultIndex : 0;
          const interimParts = [];

          for (let i = startIndex; i < event.results.length; i += 1) {
            const result = event.results[i];
            const segment = String(result?.[0]?.transcript || "").trim();
            if (!segment) continue;

            if (result.isFinal) {
              const currentFinal = voiceFinalTextRef.current;
              // Guard against Android Chrome re-emitting the trailing final segment.
              if (
                currentFinal !== segment &&
                !currentFinal.endsWith(` ${segment}`)
              ) {
                voiceFinalTextRef.current = joinTranscriptParts(
                  currentFinal,
                  segment
                );
              }
            } else {
              interimParts.push(segment);
            }
          }

          const interimText = interimParts.join(" ").trim();
          const confirmedText = joinTranscriptParts(
            voiceBaseTextRef.current,
            voiceFinalTextRef.current
          );
          const combined = joinTranscriptParts(confirmedText, interimText);

          liveTranscriptRef.current = combined;
          setInterimTranscript(interimText);
          setInput(combined);
          writeSessionDraft(activeSessionIdRef.current, combined);
        };

        recognition.onerror = (event) => {
          if (recognitionRef.current !== recognition) return;
          if (event.error === "no-speech" || event.error === "aborted") {
            return;
          }
          if (
            ["not-allowed", "service-not-allowed", "audio-capture"].includes(
              event.error
            )
          ) {
            isRecordingRef.current = false;
            recognitionRef.current = null;
            setAudioError(
              "التعرف النصي من المتصفح غير متاح؛ يمكنك إرسال التسجيل الصوتي أو كتابة الأعراض."
            );
            return;
          }
          setVoiceSupportNotice(
            "تعذر التحويل الفوري للنص حالياً؛ يستمر التسجيل الصوتي ويمكنك إرساله مباشرة."
          );
        };

        recognition.onend = () => {
          if (recognitionRef.current !== recognition) return;
          recognitionRef.current = null;
          // Commit finalized speech before restarting on mobile browsers that stop on silence.
          voiceBaseTextRef.current = joinTranscriptParts(
            voiceBaseTextRef.current,
            voiceFinalTextRef.current
          );
          voiceFinalTextRef.current = "";
          setInterimTranscript("");

          if (isRecordingRef.current) {
            window.setTimeout(() => {
              if (isRecordingRef.current && !recognitionRef.current) {
                launchRecognition();
              }
            }, 150);
          }
        };

        recognitionRef.current = recognition;
        recognition.start();
      } catch {
        recognitionRef.current = null;
        setVoiceSupportNotice(
          "التحويل الفوري للنص غير متاح؛ يستمر التسجيل الصوتي ويمكنك إرساله مباشرة."
        );
      }
    };

    launchRecognition();
  }

  async function startRecording() {
    if (recordingControlRef.current) return;
    setAudioError(null);
    setVoiceSupportNotice(null);
    const requestId = recordingRequestIdRef.current + 1;
    recordingRequestIdRef.current = requestId;
    const targetSessionId = activeSessionId;
    const startingText = input.trim();
    liveTranscriptRef.current = startingText;
    voiceBaseTextRef.current = startingText;
    voiceFinalTextRef.current = "";

    let stream = null;
    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error("المتصفح لا يدعم تسجيل الصوت.");
      }
      if (typeof MediaRecorder === "undefined") {
        throw new Error("المتصفح لا يدعم تسجيل الصوت.");
      }

      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (
        requestId !== recordingRequestIdRef.current ||
        activeSessionIdRef.current !== targetSessionId
      ) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }

      let recorderOptions;
      if (typeof MediaRecorder.isTypeSupported === "function") {
        if (MediaRecorder.isTypeSupported("audio/webm;codecs=opus")) {
          recorderOptions = { mimeType: "audio/webm;codecs=opus" };
        } else if (MediaRecorder.isTypeSupported("audio/webm")) {
          recorderOptions = { mimeType: "audio/webm" };
        } else if (MediaRecorder.isTypeSupported("audio/mp4")) {
          recorderOptions = { mimeType: "audio/mp4" };
        }
      }
      const mediaRecorder = recorderOptions
        ? new MediaRecorder(stream, recorderOptions)
        : new MediaRecorder(stream);
      const audioChunks = [];
      const control = {
        action: "draft",
        sessionId: targetSessionId,
        recorder: mediaRecorder,
        stream,
      };

      recordingControlRef.current = control;
      mediaRecorderRef.current = mediaRecorder;
      mediaStreamRef.current = stream;
      mediaRecorder.ondataavailable = (event) => {
        if (event.data?.size > 0) audioChunks.push(event.data);
      };
      mediaRecorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        if (mediaStreamRef.current === stream) mediaStreamRef.current = null;
        if (mediaRecorderRef.current === mediaRecorder) {
          mediaRecorderRef.current = null;
        }
        if (recordingControlRef.current === control) {
          recordingControlRef.current = null;
          clearRecordingTimer();
        }
        isRecordingRef.current = false;
        setInterimTranscript("");
        const action = control.action;
        if (action === "discard") return;

        const audioBlob = new Blob(audioChunks, {
          type: mediaRecorder.mimeType || "audio/webm",
        });
        setIsRecording(false);

        if (action === "send") {
          const fallbackText = liveTranscriptRef.current.trim();
          setHasVoiceDraft(false);
          clearSessionDraft(targetSessionId);
          if (audioBlob.size > 0) {
            await processRecordedAudio(audioBlob, fallbackText, targetSessionId);
          } else if (fallbackText) {
            await submitTriageText(fallbackText);
          } else {
            setIsLoading(false);
            setAudioError("لم يتم التقاط صوت أو نص واضح؛ يرجى المحاولة مرة أخرى أو الكتابة.");
          }
          return;
        }

        setHasVoiceDraft(true);
        if (audioBlob.size === 0 && !liveTranscriptRef.current.trim()) {
          setAudioError("لم يتم التقاط أي صوت، يرجى استكمال التسجيل أو المحاولة مرة أخرى.");
        }
      };

      mediaRecorder.start(250);
      isRecordingRef.current = true;
      setHasVoiceDraft(true);
      setIsRecording(true);
      setRecordingSeconds(0);
      startBrowserRecognition(startingText);
      recordingTimerRef.current = setInterval(() => {
        setRecordingSeconds((seconds) => seconds + 1);
      }, 1000);
    } catch (err) {
      stream?.getTracks().forEach((track) => track.stop());
      if (requestId !== recordingRequestIdRef.current) return;
      const control = recordingControlRef.current;
      if (control?.stream === stream) {
        control.action = "discard";
        recordingControlRef.current = null;
        if (mediaRecorderRef.current === control.recorder) {
          mediaRecorderRef.current = null;
        }
        if (mediaStreamRef.current === stream) mediaStreamRef.current = null;
      }
      isRecordingRef.current = false;
      console.warn("Microphone access error:", err);
      setAudioError(
        "تعذر الوصول إلى الميكروفون. يرجى التحقق من أذونات المتصفح أو كتابة الأعراض نصياً."
      );
      setIsRecording(false);
      setHasVoiceDraft(false);
    }
  }

  function pauseRecording() {
    const control = recordingControlRef.current;
    if (!control || control.recorder.state !== "recording") return;
    try {
      control.recorder.pause();
      clearRecordingTimer();
      stopBrowserRecognition();
      const confirmed = joinTranscriptParts(
        voiceBaseTextRef.current,
        voiceFinalTextRef.current,
        interimTranscript
      );
      if (confirmed) {
        liveTranscriptRef.current = confirmed;
        voiceBaseTextRef.current = confirmed;
        voiceFinalTextRef.current = "";
        setInput(confirmed);
        writeSessionDraft(activeSessionIdRef.current, confirmed);
      }
      setIsRecording(false);
      setHasVoiceDraft(true);
    } catch (err) {
      console.warn("Unable to pause microphone recording:", err);
      setAudioError("تعذر إيقاف التسجيل مؤقتاً؛ يمكنك إيقافه أو كتابة الأعراض.");
    }
  }

  function resumeRecording() {
    const control = recordingControlRef.current;
    if (!control || control.recorder.state !== "paused") return;
    try {
      control.recorder.resume();
      setAudioError(null);
      isRecordingRef.current = true;
      setIsRecording(true);
      const currentText = input.trim() || liveTranscriptRef.current;
      liveTranscriptRef.current = currentText;
      startBrowserRecognition(currentText);
      recordingTimerRef.current = setInterval(() => {
        setRecordingSeconds((seconds) => seconds + 1);
      }, 1000);
    } catch (err) {
      console.warn("Unable to resume microphone recording:", err);
      setAudioError("تعذر استكمال التسجيل؛ يمكنك إرسال النص الظاهر أو كتابة الأعراض.");
    }
  }

  function sendVoiceRecording() {
    const control = recordingControlRef.current;
    if (!control || isRecording) return;
    const fallbackText = (input.trim() || liveTranscriptRef.current).trim();
    liveTranscriptRef.current = fallbackText;
    control.action = "send";
    clearRecordingTimer();
    stopBrowserRecognition();
    setAudioError(null);
    setVoiceSupportNotice(null);
    clearSessionDraft(control.sessionId);
    setInput("");
    setIsLoading(true);
    setHasVoiceDraft(false);
    try {
      control.recorder.stop();
    } catch (err) {
      console.warn("Unable to finalize voice recording:", err);
      control.action = "discard";
      control.stream.getTracks().forEach((track) => track.stop());
      recordingControlRef.current = null;
      mediaRecorderRef.current = null;
      mediaStreamRef.current = null;
      setIsLoading(false);
      if (fallbackText) {
        setInput(fallbackText);
        writeSessionDraft(control.sessionId, fallbackText);
      }
      setAudioError("تعذر تجهيز التسجيل؛ النص المحوّل ما زال متاحاً للإرسال.");
    }
  }

  function discardVoiceRecording({ clearInput = false } = {}) {
    recordingRequestIdRef.current += 1;
    clearRecordingTimer();
    stopBrowserRecognition();
    const control = recordingControlRef.current;
    if (control) {
      control.action = "discard";
      recordingControlRef.current = null;
      if (mediaRecorderRef.current === control.recorder) {
        mediaRecorderRef.current = null;
      }
      if (mediaStreamRef.current === control.stream) {
        mediaStreamRef.current = null;
      }
      control.stream.getTracks().forEach((track) => track.stop());
      if (control.recorder.state !== "inactive") {
        try {
          control.recorder.stop();
        } catch {
          // The stream is already stopped and the draft is discarded.
        }
      }
    }
    setIsRecording(false);
    setHasVoiceDraft(false);
    setInterimTranscript("");
    if (clearInput) {
      setInput("");
      liveTranscriptRef.current = "";
      voiceBaseTextRef.current = "";
      voiceFinalTextRef.current = "";
      clearSessionDraft(activeSessionIdRef.current);
      if (textareaRef.current) textareaRef.current.style.height = "auto";
    }
  }

  async function processRecordedAudio(audioBlob, fallbackText, targetSessionId) {
    const priorMessages =
      sessions.find((sess) => sess.id === targetSessionId)?.messages || [];
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setIsLoading(true);
    setNetworkError(null);

    const reader = new FileReader();
    reader.onload = async () => {
      if (
        controller.signal.aborted ||
        activeSessionIdRef.current !== targetSessionId
      ) {
        return;
      }

      const base64Data = reader.result;
      const cleanFallback = fallbackText.trim();
      const userText = cleanFallback || "جارٍ تحويل التسجيل الصوتي إلى نص...";
      const audioExt = getAudioExtension(audioBlob?.type || "audio/webm");

      const userMessage = {
        id: crypto.randomUUID(),
        role: "user",
        text: userText,
        isVoice: true,
        time: new Date().toLocaleTimeString("ar-EG", {
          hour: "2-digit",
          minute: "2-digit",
        }),
      };
      appendMessageToSession(
        targetSessionId,
        userMessage,
        cleanFallback || undefined
      );

      try {
        const result = await sendVoiceTriage({
          session_id: targetSessionId,
          audio_base64: base64Data,
          filename: `patient_voice.${audioExt}`,
          language: "ar",
          fallback_text: cleanFallback || null,
          include_synthesis: false,
          patient_profile: patientProfilePayload,
          signal: controller.signal,
        });

        if (
          controller.signal.aborted ||
          activeSessionIdRef.current !== targetSessionId
        ) {
          return;
        }

        const triageData = result.triage || result;
        const transcriptText = String(result.transcription?.text || "").trim();
        const complaintText = transcriptText || cleanFallback;
        const displayedUserText =
          complaintText || "لم يتم التعرف على التسجيل الصوتي؛ اكتب الأعراض أو أعد التسجيل.";
        const resolvedUserMessage = { ...userMessage, text: displayedUserText };
        updateMessageInSession(
          targetSessionId,
          userMessage.id,
          { text: displayedUserText },
          complaintText || undefined
        );

        const assistantMessage = {
          id: crypto.randomUUID(),
          role: "assistant",
          data: triageData,
          originalInput: complaintText,
          synthesis: result.synthesis || null,
        };
        appendMessageToSession(targetSessionId, assistantMessage);

        const isFinalTurn =
          triageData?.urgency_level === 4 ||
          triageData?.escalation_triggered === true ||
          !triageData?.clarifying_questions?.length;
        if (isFinalTurn && complaintText) {
          recordSavedPass({
            triageData,
            patientComplaint: complaintText,
            chatHistory: [...priorMessages, resolvedUserMessage, assistantMessage],
            sessionId: targetSessionId,
          });
        }
      } catch (err) {
        if (err?.name === "AbortError" || controller.signal.aborted) return;
        if (activeSessionIdRef.current !== targetSessionId) return;

        console.warn("Voice triage connection error:", err);
        if (cleanFallback) {
          setNetworkError(
            "تعذرت معالجة التسجيل؛ يجري استخدام النص الذي راجعته لإكمال الفرز."
          );
          try {
            const textResponse = await sendTriageRequest({
              session_id: targetSessionId,
              user_input: cleanFallback,
              input_mode: "text",
              patient_profile: patientProfilePayload,
              signal: controller.signal,
            });
            if (
              controller.signal.aborted ||
              activeSessionIdRef.current !== targetSessionId
            ) {
              return;
            }
            setNetworkError(null);
            const assistantMessage = {
              id: crypto.randomUUID(),
              role: "assistant",
              data: textResponse,
              originalInput: cleanFallback,
            };
            appendMessageToSession(targetSessionId, assistantMessage);
            const isFinalTurn =
              textResponse?.urgency_level === 4 ||
              textResponse?.escalation_triggered === true ||
              !textResponse?.clarifying_questions?.length;
            if (isFinalTurn && cleanFallback) {
              recordSavedPass({
                triageData: textResponse,
                patientComplaint: cleanFallback,
                chatHistory: [...priorMessages, userMessage, assistantMessage],
                sessionId: targetSessionId,
              });
            }
            return;
          } catch (fallbackError) {
            if (
              fallbackError?.name === "AbortError" ||
              controller.signal.aborted
            ) {
              return;
            }
            console.warn("Transcript fallback connection error:", fallbackError);
          }
        }
        setNetworkError("تعذر الاتصال بخدمة الفرز حالياً — تم عرض التوجيه الطبي الآمن كبديل.");

        const fallbackData = {
          ...SAFE_FALLBACK_RESPONSE,
          session_id: targetSessionId,
        };

        const fallbackMessage = {
          id: crypto.randomUUID(),
          role: "assistant",
          data: fallbackData,
          isFallback: true,
          originalInput: cleanFallback,
        };
        appendMessageToSession(targetSessionId, fallbackMessage);
        if (cleanFallback) {
          recordSavedPass({
            triageData: fallbackData,
            patientComplaint: cleanFallback,
            chatHistory: [...priorMessages, userMessage, fallbackMessage],
            sessionId: targetSessionId,
          });
        }
      } finally {
        if (
          abortControllerRef.current === controller &&
          activeSessionIdRef.current === targetSessionId
        ) {
          setIsLoading(false);
          abortControllerRef.current = null;
        }
      }
    };

    reader.onerror = () => {
      if (
        controller.signal.aborted ||
        activeSessionIdRef.current !== targetSessionId
      ) {
        return;
      }
      setAudioError(
        fallbackText.trim()
          ? "تعذر قراءة التسجيل الصوتي؛ النص المحوّل ما زال في خانة الكتابة ويمكنك إرساله."
          : "حدث خطأ أثناء قراءة التسجيل الصوتي؛ يمكنك كتابة الأعراض وإرسالها."
      );
      if (fallbackText.trim()) setInput(fallbackText.trim());
      setIsLoading(false);
      if (abortControllerRef.current === controller) {
        abortControllerRef.current = null;
      }
    };

    reader.readAsDataURL(audioBlob);
  }

  const hasVaultContext = Boolean(
    patientVault.age ||
      patientVault.gender ||
      patientVault.chronicConditions.length > 0
  );

  return (
    <div className="relative flex min-h-0 flex-1 bg-[#F8FAFC] dark:bg-[#0F172A]">
      {isMobileSidebarOpen && (
        <div
          aria-hidden="true"
          onClick={() => setIsMobileSidebarOpen(false)}
          className="fixed inset-0 z-30 bg-slate-900/40 backdrop-blur-[1px] md:hidden print:hidden"
        />
      )}

      {/* Collapsible Right-Side Chat History Sidebar (RTL Right Edge) */}
      <aside
        aria-label="سجل المحادثات المؤقت"
        className={`shrink-0 flex-col border-e border-slate-200 bg-white transition-all dark:border-slate-800 dark:bg-slate-900 print:hidden ${
          isMobileSidebarOpen
            ? "fixed inset-y-0 start-0 z-40 flex w-72 max-w-[85vw] shadow-2xl md:static md:z-auto md:shadow-none"
            : isSidebarOpen
            ? "hidden md:flex md:w-72"
            : "hidden"
        }`}
      >
        <div className="p-3 md:p-4 border-b border-slate-200 dark:border-slate-800 space-y-2.5 md:space-y-3">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleNewSession}
              className="flex flex-1 items-center justify-center gap-2 rounded-2xl bg-[#0D9488] px-4 py-2.5 text-xs sm:text-sm font-extrabold text-white shadow-xs hover:bg-teal-700 transition-colors cursor-pointer"
            >
              <span>+</span>
              <span>محادثة جديدة</span>
            </button>
            <button
              type="button"
              onClick={() => setIsMobileSidebarOpen(false)}
              aria-label="إغلاق سجل المحادثات"
              className="md:hidden flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-slate-200 bg-slate-50 text-xs font-bold text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300 cursor-pointer"
            >
              ✕
            </button>
          </div>

          {hasVaultContext && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/80 px-3 py-2 text-[11px] text-emerald-900 dark:border-emerald-800/60 dark:bg-emerald-950/40 dark:text-emerald-200">
              <span className="font-bold">✓ الخزنة المؤقتة مفعّلة:</span>{" "}
              {patientVault.age || "عمر غير محدد"}
              {patientVault.chronicConditions.length > 0
                ? ` • ${patientVault.chronicConditions.join("، ")}`
                : ""}
            </div>
          )}
        </div>

        {/* In-Memory Conversation Sessions List */}
        <div className="min-h-0 flex-1 overflow-y-auto p-3 space-y-1.5">
          <div className="px-2 py-1">
            <p className="text-[11px] font-bold text-slate-500">
              {authStatus === "authenticated"
                ? `محادثات محفوظة على حسابك (${sessions.length})`
                : `جلسات محفوظة على هذا الجهاز (${sessions.length})`}
            </p>
            <p className="mt-1 text-[10px] leading-4 text-slate-400">
              {authStatus === "authenticated"
                ? workspaceSyncStatus === "syncing"
                  ? "جارٍ مزامنة المحادثات والملف الطبي مع حسابك..."
                  : workspaceSyncStatus === "error"
                    ? workspaceSyncError || "تعذرت مزامنة بيانات الحساب."
                    : "تُحفظ في حسابك ويمكن استعادتها بعد تسجيل الدخول من جهاز آخر."
                : "تُحفظ محلياً في هذا المتصفح فقط، ولا تُرفع إلى الخادم."}
            </p>
            {authStatus === "authenticated" && (
              <p className="mt-1 text-[10px] leading-4 text-slate-400">
                قد تحتوي المحادثات على معلومات صحية أو تعريفية كتبتها، وتُزامن مع قاعدة بيانات الحساب.
              </p>
            )}
            {authStatus === "unavailable" && workspaceSyncError && (
              <p className="mt-1 text-[10px] leading-4 text-amber-700 dark:text-amber-300" role="alert">
                {workspaceSyncError}
              </p>
            )}
          </div>
          {sessions.map((sess) => {
            const isCurrent = sess.id === activeSessionId;
            const isRenaming = renamingSessionId === sess.id;
            const isMenuOpen = sessionActionsId === sess.id;
            return (
              <div
                key={sess.id}
                className="relative flex items-stretch gap-1"
                onContextMenu={(event) => {
                  event.preventDefault();
                  setSessionActionsId(sess.id);
                }}
              >
                {isRenaming ? (
                  <form
                    onSubmit={(event) => saveSessionRename(event, sess.id)}
                    className="flex min-w-0 flex-1 items-center gap-1 rounded-xl border border-teal-300 bg-white p-2 dark:border-teal-700 dark:bg-slate-950"
                  >
                    <label className="sr-only" htmlFor={`session-title-${sess.id}`}>
                      اسم المحادثة
                    </label>
                    <input
                      id={`session-title-${sess.id}`}
                      autoFocus
                      value={sessionTitleDraft}
                      onChange={(event) => setSessionTitleDraft(event.target.value)}
                      maxLength={60}
                      className="min-w-0 flex-1 rounded-lg bg-transparent px-2 py-1 text-xs outline-none"
                      aria-label="اسم المحادثة"
                    />
                    <button
                      type="submit"
                      className="rounded-lg bg-teal-600 px-2 py-1 text-[10px] font-bold text-white hover:bg-teal-700 cursor-pointer"
                    >
                      حفظ
                    </button>
                    <button
                      type="button"
                      onClick={cancelRenameSession}
                      className="rounded-lg px-2 py-1 text-[10px] font-bold text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                    >
                      إلغاء
                    </button>
                  </form>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => handleSelectSession(sess.id)}
                      className={`min-w-0 flex-1 rounded-xl px-3 py-2.5 text-start transition-colors cursor-pointer ${
                        isCurrent
                          ? "bg-teal-50 text-[#0D9488] border border-teal-200 font-bold dark:bg-teal-950/50 dark:text-teal-300 dark:border-teal-800"
                          : "text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800"
                      }`}
                    >
                      <div className="truncate text-xs">{sess.title}</div>
                      <div className="mt-1 flex items-center justify-between gap-2 text-[10px] opacity-70">
                        <span className="font-en truncate" dir="ltr">
                          {sess.id}
                        </span>
                        <span className="shrink-0">{sess.messages.length} رسالة</span>
                      </div>
                    </button>
                    <div
                      ref={isMenuOpen ? sessionActionsRef : null}
                      className="relative shrink-0 self-center"
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setSessionActionsId((current) =>
                            current === sess.id ? null : sess.id
                          )
                        }
                        aria-label={`خيارات المحادثة ${sess.title}`}
                        aria-haspopup="menu"
                        aria-expanded={isMenuOpen}
                        title="خيارات المحادثة"
                        className="rounded-lg px-2 py-2 text-sm font-bold text-slate-500 hover:bg-slate-100 hover:text-slate-800 dark:text-slate-300 dark:hover:bg-slate-800 cursor-pointer"
                      >
                        ⋯
                      </button>
                      {isMenuOpen && (
                        <div
                          role="menu"
                          className="absolute end-0 top-full z-20 mt-1 min-w-36 rounded-xl border border-slate-200 bg-white p-1 shadow-lg dark:border-slate-700 dark:bg-slate-900"
                        >
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => beginRenameSession(sess.id, sess.title)}
                            className="w-full rounded-lg px-3 py-2 text-start text-xs font-semibold text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800 cursor-pointer"
                          >
                            إعادة تسمية
                          </button>
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => handleDeleteSession(sess.id, sess.title)}
                            className="w-full rounded-lg px-3 py-2 text-start text-xs font-semibold text-rose-600 hover:bg-rose-50 dark:text-rose-300 dark:hover:bg-rose-950/40 cursor-pointer"
                          >
                            حذف المحادثة
                          </button>
                        </div>
                      )}
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>

        {/* Quick Links to Archive & Profile */}
        <div className="border-t border-slate-200 p-3 space-y-1.5 text-xs dark:border-slate-800">
          <Link
            to="/history"
            className="flex items-center justify-between rounded-xl px-3 py-2 font-semibold text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            <span>📄 أرشيف البطاقات</span>
            <span className="font-en rounded-full bg-slate-200 px-2 py-0.5 text-[10px] dark:bg-slate-700">
              {savedPasses.length}
            </span>
          </Link>
          <Link
            to="/profile"
            className="flex items-center justify-between rounded-xl px-3 py-2 font-semibold text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            <span>🛡️ الخزنة الصحية المؤقتة</span>
          </Link>
        </div>
      </aside>

      {/* Main Gemini-Style Chat Workspace */}
      <main className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* Workspace Toolbar */}
        <div className="shrink-0 flex flex-wrap items-center justify-between gap-1.5 border-b border-slate-200 bg-white/80 px-3 py-1.5 md:gap-2 md:px-4 md:py-2.5 dark:border-slate-800 dark:bg-slate-900/80 print:hidden">
          <div className="flex min-w-0 items-center gap-1.5 md:gap-2">
            <button
              type="button"
              onClick={() => setIsSidebarOpen((v) => !v)}
              className="hidden md:inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 cursor-pointer"
            >
              <span>{isSidebarOpen ? "إخفاء السجل" : "إظهار السجل"}</span>
            </button>
            <button
              type="button"
              onClick={() => setIsMobileSidebarOpen((v) => !v)}
              aria-expanded={isMobileSidebarOpen}
              className="md:hidden inline-flex items-center gap-1 rounded-xl border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-semibold text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 cursor-pointer"
            >
              <span>السجل ({sessions.length})</span>
            </button>
            <button
              type="button"
              onClick={handleNewSession}
              className="md:hidden inline-flex items-center gap-1 rounded-xl bg-[#0D9488] px-2.5 py-1 text-[11px] font-bold text-white cursor-pointer"
            >
              <span>+ محادثة جديدة</span>
            </button>
            <span className="font-en truncate max-w-[105px] sm:max-w-none rounded-lg bg-slate-100 px-2 py-0.5 text-[10px] text-slate-600 dark:bg-slate-800 dark:text-slate-300 md:px-2.5 md:py-1 md:text-[11px]">
              {activeSessionId}
            </span>
          </div>

          <div className="flex items-center gap-1.5 md:gap-2">
            <button
              type="button"
              onClick={() => setIsDemoMode((v) => !v)}
              className={`rounded-xl px-2.5 py-1 text-[11px] font-semibold transition-colors cursor-pointer md:px-3 md:py-1.5 md:text-xs ${
                isDemoMode
                  ? "border border-amber-300 bg-amber-100 text-amber-900 dark:border-amber-700 dark:bg-amber-950/60 dark:text-amber-200"
                  : "bg-slate-100 text-slate-600 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300"
              }`}
            >
              {isDemoMode ? "إخفاء المعاينة التجريبية" : "معاينة بطاقة Mock"}
            </button>
          </div>
        </div>

        {/* Collapsible Mock Card Preview Selector */}
        {isDemoMode && (
          <div className="shrink-0 border-b border-amber-200 bg-amber-50/70 px-4 py-2.5 dark:border-amber-800 dark:bg-amber-950/30 print:hidden">
            <div className="mx-auto flex max-w-4xl flex-wrap items-center gap-3">
              <label
                htmlFor="demo-case"
                className="text-xs font-bold text-amber-950 dark:text-amber-200"
              >
                معاينة سريعة لمستويات الفرز:
              </label>
              <select
                id="demo-case"
                value={selectedCase}
                onChange={(e) => setSelectedCase(e.target.value)}
                className="flex-1 min-w-[240px] rounded-xl border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-800 dark:border-amber-700 dark:bg-slate-900 dark:text-slate-100"
              >
                <option value="0">المستوى 4 — طوارئ قصوى (Emergency Escalation)</option>
                <option value="1">المستوى 2 — إحالة عاجلة (Urgent Specialist)</option>
                <option value="2">المستوى 3 — حالة غير واضحة (Ambiguous)</option>
                <option value="3">المستوى 1 — إحالة روتينية (Routine Specialist)</option>
              </select>
            </div>
          </div>
        )}

        {/* Network & Audio Alerts */}
        {networkError && (
          <aside
            role="alert"
            className="shrink-0 flex items-center justify-between border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-200 print:hidden"
          >
            <span>⚠️ {networkError}</span>
            <button
              type="button"
              onClick={() => setNetworkError(null)}
              className="font-bold cursor-pointer"
            >
              ✕
            </button>
          </aside>
        )}

        {audioError && (
          <aside
            role="alert"
            className="shrink-0 flex items-center justify-between border-b border-amber-200 bg-amber-50 px-3 py-1.5 text-xs font-semibold text-amber-800 dark:border-amber-900 dark:bg-amber-950/60 dark:text-amber-200 md:px-4 md:py-2 print:hidden"
          >
            <span>🎙️ {audioError}</span>
            <button
              type="button"
              onClick={() => setAudioError(null)}
              className="font-bold cursor-pointer"
            >
              ✕
            </button>
          </aside>
        )}

        {voiceSupportNotice && !audioError && (
          <aside
            role="status"
            aria-live="polite"
            className="shrink-0 flex items-center justify-between border-b border-indigo-200 bg-indigo-50 px-3 py-1.5 text-[11px] font-semibold text-indigo-900 dark:border-indigo-900 dark:bg-indigo-950/50 dark:text-indigo-200 md:px-4 md:py-2 md:text-xs print:hidden"
          >
            <span>ℹ️ {voiceSupportNotice}</span>
            <button
              type="button"
              onClick={() => setVoiceSupportNotice(null)}
              className="font-bold cursor-pointer"
            >
              ✕
            </button>
          </aside>
        )}

        {/* Chat Scroll Stream */}
        <section
          role="log"
          aria-label="رسائل المحادثة"
          aria-live="polite"
          className="min-h-0 flex-1 overflow-y-auto px-3 py-3 md:px-6 md:py-6"
        >
          <div className="mx-auto max-w-4xl space-y-3 md:space-y-6">
            {isDemoMode && (
              <div className="rounded-3xl border-2 border-dashed border-amber-300 bg-amber-50/40 p-4 dark:border-amber-700 dark:bg-amber-950/20">
                <span className="mb-2 inline-block rounded-md bg-amber-200 px-2.5 py-0.5 text-[10px] font-bold text-amber-950">
                  معاينة بطاقة تجريبية
                </span>
                <TriageCard
                  response={mockResponses[Number(selectedCase)]}
                  patientComplaint="حالة تجريبية منتقاة للمعاينة"
                  sessionId={activeSessionId}
                  hospitalCacheId={`demo-${selectedCase}`}
                  isDemo
                />
              </div>
            )}

            {/* Gemini-Style Empty State with Quick-Start Egyptian Arabic Chips */}
            {messages.length === 0 && !isDemoMode && (
              <div className="py-4 text-center space-y-3.5 md:py-10 md:space-y-6">
                <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-gradient-to-br from-[#0D9488] to-[#4F46E5] text-2xl text-white shadow-lg shadow-teal-600/20 md:h-16 md:w-16 md:rounded-3xl md:text-3xl">
                  🩺
                </div>

                <div className="space-y-1.5 md:space-y-2">
                  <h1 className="text-xl font-black text-slate-900 dark:text-white sm:text-2xl md:text-3xl">
                    أهلاً بك في مساحة الفرز الذكي
                  </h1>
                  <p className="mx-auto max-w-xl text-xs leading-6 text-slate-600 dark:text-slate-300 md:text-sm md:leading-7">
                    اوصف أعراضك بالعامية المصرية أو اضغط على زر الصوت البنفسجي
                    بالأسفل. جميع النتائج تعتمد على فحص علامات الخطر أولاً ثم
                    التوجيه الطبي الموثق.
                  </p>
                </div>

                {/* Clickable Egyptian Arabic Quick-Start Chips */}
                <div className="mx-auto grid max-w-2xl grid-cols-1 gap-2 sm:grid-cols-2 md:gap-2.5 text-start">
                  {SUGGESTION_CHIPS.map((chip) => (
                    <button
                      key={chip.label}
                      type="button"
                      onClick={() => submitTriageText(chip.text)}
                      className="rounded-2xl border border-slate-200 bg-white p-2.5 shadow-xs hover:border-[#0D9488] hover:bg-teal-50/50 dark:border-slate-800 dark:bg-slate-900 dark:hover:border-teal-600 dark:hover:bg-teal-950/30 transition-all cursor-pointer md:p-3.5"
                    >
                      <div className="text-xs font-extrabold text-[#0D9488] dark:text-teal-400">
                        {chip.label}
                      </div>
                      <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-300 line-clamp-2">
                        {chip.text}
                      </p>
                    </button>
                  ))}
                </div>
              </div>
            )}

            {/* Message Stream: Patient Right (items-start in RTL), AI Triage Left (items-end in RTL) */}
            {messages.map((message) => {
              if (message.role === "user") {
                return (
                  <div
                    key={message.id}
                    className="flex flex-col items-start"
                  >
                    <div className="w-fit max-w-[90%] sm:max-w-[78%] rounded-2xl rounded-ts-xs bg-[#0D9488] px-4 py-3 text-white shadow-sm">
                      <div className="mb-1 flex items-center justify-between gap-4 text-[11px] font-bold text-teal-100">
                        <span>
                          {message.isVoice ? "أنت (صوتياً 🎙️)" : "شكوى المريض"}
                        </span>
                        <span>{message.time}</span>
                      </div>
                      <p className="whitespace-pre-wrap text-sm leading-7 [overflow-wrap:anywhere]">
                        {message.text}
                      </p>
                    </div>
                  </div>
                );
              }

              if (message.role === "assistant") {
                return (
                  <div key={message.id} className="flex flex-col items-end">
                    <div className="w-full lg:w-[92%]">
                      <TriageCard
                        response={message.data}
                        patientComplaint={message.originalInput}
                        prefetchedSynthesis={message.synthesis}
                        sessionId={activeSessionId}
                        hospitalCacheId={message.id}
                        onSelectClarifyingQuestion={(q) => {
                          setInput((prev) => {
                            const nextVal = prev ? `${prev} — ${q}: ` : `${q}: `;
                            writeSessionDraft(activeSessionId, nextVal);
                            return nextVal;
                          });
                          textareaRef.current?.focus();
                        }}
                      />
                    </div>
                  </div>
                );
              }

              return null;
            })}

            {/* Loading State */}
            {isLoading && (
              <div
                role="status"
                aria-live="polite"
                className="flex items-center gap-3 rounded-2xl border border-indigo-200 bg-indigo-50/70 p-4 dark:border-indigo-800 dark:bg-indigo-950/40"
              >
                <div className="h-5 w-5 shrink-0 animate-spin rounded-full border-2 border-[#4F46E5] border-t-transparent" />
                <div>
                  <p className="text-sm font-bold text-slate-900 dark:text-white">
                    جاري فحص علامات الخطورة ومطابقة المصادر الطبية...
                  </p>
                  <p className="text-xs text-slate-600 dark:text-slate-300">
                    يتم تحليل الأعراض وتحديد التخصص الأنسب بأمان
                  </p>
                </div>
              </div>
            )}

            <div ref={chatScrollAnchorRef} />
          </div>
        </section>

        {/* Bottom Gemini-Style Input Bar + Animated Indigo Voice Orb */}
        <footer className="shrink-0 border-t border-slate-200 bg-white px-3 py-2 md:px-4 md:py-3.5 dark:border-slate-800 dark:bg-slate-900 print:hidden">
          <div className="mx-auto max-w-4xl">
            {isRecording && (
              <div className="mb-2 md:mb-3 rounded-2xl border border-indigo-300 bg-indigo-50 px-3 py-1.5 md:px-4 md:py-2 text-indigo-950 dark:border-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-100">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="h-2.5 w-2.5 md:h-3 md:w-3 shrink-0 rounded-full bg-red-600 animate-ping" />
                    <span className="text-xs sm:text-sm font-bold">
                      جاري التسجيل الصوتي ({recordingSeconds} ثانية)... تحدث بوضوح بالعامية
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={pauseRecording}
                    className="shrink-0 rounded-xl bg-red-600 px-3 py-1 md:px-3.5 md:py-1.5 text-xs font-extrabold text-white hover:bg-red-700 cursor-pointer"
                  >
                    إيقاف مؤقت
                  </button>
                </div>
                {interimTranscript && (
                  <p
                    aria-live="polite"
                    className="mt-1.5 truncate rounded-lg bg-white/80 px-2.5 py-1 text-[11px] font-medium text-indigo-900 dark:bg-slate-900/70 dark:text-indigo-200"
                  >
                    {interimTranscript}
                  </p>
                )}
              </div>
            )}

            {hasVoiceDraft && !isRecording && (
              <div
                role="status"
                aria-live="polite"
                className="mb-2 md:mb-3 flex flex-wrap items-center justify-between gap-2 rounded-2xl border border-amber-300 bg-amber-50 px-3 py-1.5 md:px-4 md:py-2 text-amber-950 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-100"
              >
                <span className="text-xs sm:text-sm font-bold">
                  التسجيل متوقف مؤقتاً. راجع النص أو استكمل التسجيل، ثم اختر طريقة الإرسال.
                </span>
                <div className="flex flex-wrap gap-1.5 md:gap-2">
                  <button
                    type="button"
                    onClick={resumeRecording}
                    disabled={isLoading}
                    className="rounded-xl border border-amber-400 px-2.5 py-1 md:px-3 md:py-1.5 text-xs font-bold hover:bg-amber-100 dark:hover:bg-amber-900 cursor-pointer disabled:opacity-50"
                  >
                    استكمال التسجيل
                  </button>
                  <button
                    type="button"
                    onClick={sendVoiceRecording}
                    disabled={isLoading}
                    className="rounded-xl bg-[#0D9488] px-2.5 py-1 md:px-3 md:py-1.5 text-xs font-bold text-white hover:bg-teal-700 cursor-pointer disabled:opacity-50"
                  >
                    إرسال التسجيل الصوتي
                  </button>
                  <button
                    type="button"
                    onClick={() => discardVoiceRecording({ clearInput: true })}
                    disabled={isLoading}
                    className="rounded-xl border border-amber-400 px-2.5 py-1 md:px-3 md:py-1.5 text-xs font-bold hover:bg-amber-100 dark:hover:bg-amber-900 cursor-pointer disabled:opacity-50"
                  >
                    مسح التسجيل
                  </button>
                </div>
              </div>
            )}

            <form onSubmit={handleSubmit}>
              <label htmlFor="symptoms" className="sr-only">
                وصف الأعراض
              </label>

              <div className="flex items-end gap-1.5 md:gap-2.5 rounded-2xl border border-slate-300 bg-slate-50/70 p-1.5 md:p-2 focus-within:border-[#0D9488] focus-within:ring-2 focus-within:ring-teal-100 dark:border-slate-700 dark:bg-slate-800/80 dark:focus-within:ring-teal-900/40">
                <textarea
                  ref={textareaRef}
                  id="symptoms"
                  rows={1}
                  value={input}
                  onChange={handleInputChange}
                  onKeyDown={handleKeyDown}
                  placeholder={
                    hasVoiceDraft && !isRecording
                      ? "راجع النص المحوّل أو اكتب وصفك، ثم أرسله كنص أو استكمل التسجيل..."
                      : "اكتب أعراضك هنا بالعامية المصرية (مثال: عندي صداع وزغللة من الصبح)..."
                  }
                  maxLength={1500}
                  disabled={isLoading || isRecording}
                  className="min-w-0 flex-1 resize-none bg-transparent px-2 py-1.5 md:px-3 md:py-2 text-sm leading-6 text-slate-900 outline-none placeholder:text-slate-400 disabled:opacity-60 dark:text-white"
                />

                {/* Animated Circular Indigo Voice Orb */}
                <button
                  type="button"
                  onClick={
                    isRecording
                      ? pauseRecording
                      : hasVoiceDraft
                      ? resumeRecording
                      : startRecording
                  }
                  disabled={isLoading}
                  aria-label={
                    isRecording
                      ? "إيقاف التسجيل مؤقتاً"
                      : hasVoiceDraft
                      ? "استكمال التسجيل الصوتي"
                      : "تسجيل الأعراض بالصوت"
                  }
                  title={
                    isRecording
                      ? "إيقاف التسجيل مؤقتاً للاختيار بين الإرسال والاستكمال"
                      : hasVoiceDraft
                      ? "استكمال التسجيل الصوتي"
                      : "التحدث بالصوت (Voice Orb)"
                  }
                  className={`flex h-10 w-10 md:h-11 md:w-11 shrink-0 items-center justify-center rounded-full text-white shadow-md transition-all cursor-pointer disabled:opacity-50 ${
                    isRecording
                      ? "bg-red-600 ring-4 ring-red-300 animate-pulse"
                      : "bg-[#4F46E5] hover:bg-indigo-700 voice-orb-idle"
                  }`}
                >
                  {isRecording ? (
                    <span className="h-3.5 w-3.5 rounded-xs bg-white" />
                  ) : (
                    <svg
                      xmlns="http://www.w3.org/2000/svg"
                      width="20"
                      height="20"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2.2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      aria-hidden="true"
                    >
                      <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                      <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                      <line x1="12" x2="12" y1="19" y2="22" />
                    </svg>
                  )}
                </button>

                {/* Send Button */}
                <button
                  type="submit"
                  disabled={!input.trim() || isLoading || isRecording}
                  className="shrink-0 rounded-xl bg-[#0D9488] px-3 py-2 md:px-4 md:py-2.5 text-xs md:text-sm font-extrabold text-white shadow-xs hover:bg-teal-700 disabled:cursor-not-allowed disabled:opacity-50 transition-colors cursor-pointer"
                >
                  إرسال
                </button>
              </div>

              <div className="mt-1.5 md:mt-2 flex items-center justify-between gap-2 text-[10px] leading-4 md:text-[11px] text-slate-500 dark:text-slate-400">
                <span>
                  {authStatus === "authenticated"
                    ? "🔒 تُحفظ محادثات حسابك على هذا المتصفح فقط؛ تجنب كتابة اسمك أو رقم هاتفك ويمكنك حذف الجلسة من القائمة."
                    : "🔒 لا تكتب اسمك أو رقم هاتفك — المحادثة مؤقتة وتختفي عند إغلاق التبويب."}
                </span>
                <span className="font-en shrink-0" dir="ltr">
                  {input.length}/1500
                </span>
              </div>
              <p className="mt-0.5 md:mt-1 text-[10px] leading-4 md:leading-5 text-slate-400">
                عند إرسال التسجيل، يُرسل الصوت إلى مزود تحويل الكلام إلى نص المُعدّ على الخادم؛ راجع النص الظاهر قبل الإرسال.
              </p>
            </form>
          </div>
        </footer>
      </main>
    </div>
  );
}
