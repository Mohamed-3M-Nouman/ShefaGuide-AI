import { useState } from "react";

const DISCLAIMER_COLLAPSED_KEY = "shefaguide_disclaimer_collapsed";

function readCollapsedState() {
  if (typeof window === "undefined") return false;
  try {
    return window.sessionStorage.getItem(DISCLAIMER_COLLAPSED_KEY) === "true";
  } catch {
    return false;
  }
}

export default function MedicalDisclaimer() {
  const [isCollapsed, setIsCollapsed] = useState(readCollapsedState);

  function toggleCollapsed(nextValue) {
    setIsCollapsed(nextValue);
    try {
      window.sessionStorage.setItem(
        DISCLAIMER_COLLAPSED_KEY,
        nextValue ? "true" : "false"
      );
    } catch {
      // Ignore storage errors on restricted mobile browsers.
    }
  }

  return (
    <aside
      aria-label="تنبيه طبي هام"
      className="shrink-0 border-b border-amber-300/80 bg-amber-50 px-3 py-1.5 text-amber-950 dark:border-amber-700/60 dark:bg-amber-950/50 dark:text-amber-100 md:px-4 md:py-2 print:hidden"
    >
      {isCollapsed && (
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-2 text-[11px] leading-5 md:hidden">
          <button
            type="button"
            onClick={() => toggleCollapsed(false)}
            aria-expanded="false"
            aria-label="عرض التنبيه الطبي"
            className="inline-flex items-center gap-1.5 rounded-full border border-amber-300/90 bg-amber-100/80 px-2.5 py-0.5 font-bold text-amber-950 transition-colors hover:bg-amber-200/70 dark:border-amber-700 dark:bg-amber-900/60 dark:text-amber-100 cursor-pointer"
          >
            <span aria-hidden="true">ℹ️</span>
            <span>تنبيه طبي هام</span>
            <span aria-hidden="true" className="text-[10px] opacity-80">▾</span>
          </button>
          <a
            href="tel:123"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-red-600 px-2.5 py-0.5 text-[11px] font-bold text-white shadow-xs hover:bg-red-700 transition-colors"
          >
            <span>🚨 طوارئ الإسعاف:</span>
            <span className="font-en" dir="ltr">
              123
            </span>
          </a>
        </div>
      )}

      <div
        className={`mx-auto max-w-7xl flex-wrap items-center justify-between gap-1.5 text-[11px] leading-5 md:flex md:gap-2 md:text-sm md:leading-6 ${
          isCollapsed ? "hidden" : "flex"
        }`}
      >
        <p className="min-w-0 flex-1">
          <strong className="font-extrabold">تنبيه طبي هام: </strong>
          هذا التقييم مبدئي وإرشادي للتوجيه نحو التخصص الطبي المناسب فقط، ولا
          يُعد بديلاً عن التشخيص الطبي الاحترافي أو الفحص المباشر لدى الطبيب.
        </p>
        <div className="flex shrink-0 items-center gap-1.5">
          <a
            href="tel:123"
            className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-red-600 px-2.5 py-0.5 text-[11px] font-bold text-white shadow-xs hover:bg-red-700 transition-colors md:px-3 md:text-xs"
          >
            <span>🚨 طوارئ الإسعاف:</span>
            <span className="font-en" dir="ltr">
              123
            </span>
          </a>
          <button
            type="button"
            onClick={() => toggleCollapsed(true)}
            aria-expanded="true"
            aria-label="طي التنبيه الطبي"
            title="طي التنبيه الطبي"
            className="inline-flex items-center justify-center rounded-full border border-amber-300/90 bg-amber-100/80 px-2 py-0.5 text-[11px] font-bold text-amber-950 transition-colors hover:bg-amber-200/80 dark:border-amber-700 dark:bg-amber-900/60 dark:text-amber-100 md:hidden cursor-pointer"
          >
            ✕
          </button>
        </div>
      </div>
    </aside>
  );
}
