import { useEffect, useState } from "react";
import {
  fetchAdminHospitals,
  updateAdminHospitalStatus,
} from "../services/api";

export default function AdminHospitalManagement() {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("all");
  const [items, setItems] = useState([]);
  const [draftNotes, setDraftNotes] = useState({});
  const [savingIds, setSavingIds] = useState(() => new Set());
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    const timerId = window.setTimeout(async () => {
      setIsLoading(true);
      try {
        const result = await fetchAdminHospitals({ query, status });
        if (cancelled) return;
        const hospitals = Array.isArray(result?.items) ? result.items : [];
        setItems(hospitals);
        setDraftNotes(
          Object.fromEntries(hospitals.map((item) => [item.id, item.review_note || ""]))
        );
        setError("");
      } catch (requestError) {
        if (!cancelled) {
          setError(requestError?.message || "تعذر تحميل بيانات المستشفيات.");
        }
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timerId);
    };
  }, [query, status]);

  async function saveHospital(item, isActive = item.is_active) {
    setSavingIds((previous) => new Set(previous).add(item.id));
    setError("");
    try {
      const updated = await updateAdminHospitalStatus(item.id, {
        is_active: isActive,
        review_note: draftNotes[item.id] || null,
      });
      setItems((previous) => {
        if (
          (status === "active" && !updated.is_active) ||
          (status === "inactive" && updated.is_active)
        ) {
          return previous.filter((hospital) => hospital.id !== item.id);
        }
        return previous.map((hospital) =>
          hospital.id === item.id ? updated : hospital
        );
      });
      setDraftNotes((previous) => ({
        ...previous,
        [item.id]: updated.review_note || "",
      }));
    } catch (requestError) {
      setError(requestError?.message || "تعذر تحديث حالة المستشفى.");
    } finally {
      setSavingIds((previous) => {
        const next = new Set(previous);
        next.delete(item.id);
        return next;
      });
    }
  }

  return (
    <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs dark:border-slate-800 dark:bg-slate-900">
      <header className="space-y-2 border-b border-slate-200 p-4 sm:p-5 dark:border-slate-800">
        <h2 className="text-base sm:text-lg font-bold text-slate-900 dark:text-white">
          مراجعة دليل المستشفيات
        </h2>
        <p className="text-xs leading-5 text-slate-500 dark:text-slate-400">
          تعطيل السجل يمنعه من الظهور في نتائج الترشيح، وإعادة تفعيله تعيده. البيانات
          من OpenStreetMap وليست تحققاً ميدانياً؛ راجع المصدر قبل اعتماد أي سجل.
        </p>
        <div className="flex flex-wrap gap-2 pt-2">
          <label className="min-w-[220px] flex-1">
            <span className="sr-only">بحث في دليل المستشفيات</span>
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="ابحث بالاسم أو المحافظة أو رقم المصدر..."
              className="w-full rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs text-slate-900 outline-none focus:border-teal-600 focus:ring-2 focus:ring-teal-100 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            />
          </label>
          <label>
            <span className="sr-only">حالة المستشفى</span>
            <select
              value={status}
              onChange={(event) => setStatus(event.target.value)}
              className="rounded-xl border border-slate-300 bg-white px-3.5 py-2 text-xs font-semibold text-slate-800 dark:border-slate-700 dark:bg-slate-950 dark:text-white"
            >
              <option value="all">كل المستشفيات</option>
              <option value="active">المفعّلة فقط</option>
              <option value="inactive">المعطّلة فقط</option>
            </select>
          </label>
          <span className="self-center text-xs text-slate-500" aria-live="polite">
            {isLoading ? "جارٍ التحميل..." : `${items.length} سجل`}
          </span>
        </div>
      </header>

      {error && (
        <p
          role="alert"
          className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-800 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-200"
        >
          {error}
        </p>
      )}

      <div className="max-h-[65vh] overflow-auto">
        <table className="w-full min-w-[880px] text-start text-xs">
          <thead className="sticky top-0 z-10 border-b border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-800 dark:text-slate-300">
            <tr>
              <th scope="col" className="p-3 text-start font-bold">المستشفى / المصدر</th>
              <th scope="col" className="p-3 text-start font-bold">المحافظة</th>
              <th scope="col" className="p-3 text-start font-bold">ملاحظة المراجعة</th>
              <th scope="col" className="p-3 text-start font-bold">الحالة</th>
              <th scope="col" className="p-3 text-start font-bold">إجراء</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
            {isLoading && items.length === 0 ? (
              <tr><td colSpan={5} className="p-8 text-center text-slate-500">جارٍ تحميل السجلات...</td></tr>
            ) : items.length === 0 ? (
              <tr><td colSpan={5} className="p-8 text-center text-slate-500">لا توجد سجلات مطابقة.</td></tr>
            ) : (
              items.map((item) => {
                const isSaving = savingIds.has(item.id);
                return (
                  <tr key={item.id} className="align-top hover:bg-slate-50/70 dark:hover:bg-slate-800/40">
                    <td className="p-3">
                      <p className="font-bold text-slate-900 dark:text-white">{item.name_ar}</p>
                      {item.name_en && <p className="mt-1 text-slate-500">{item.name_en}</p>}
                      {item.source_url && (
                        <a
                          href={item.source_url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="mt-1 inline-block text-[10px] font-semibold text-teal-700 underline dark:text-teal-300"
                        >
                          فتح سجل المصدر
                        </a>
                      )}
                    </td>
                    <td className="p-3 text-slate-700 dark:text-slate-300">{item.governorate_ar || "غير محددة"}</td>
                    <td className="p-3">
                      <input
                        type="text"
                        maxLength={500}
                        value={draftNotes[item.id] || ""}
                        onChange={(event) =>
                          setDraftNotes((previous) => ({
                            ...previous,
                            [item.id]: event.target.value,
                          }))
                        }
                        aria-label={`ملاحظة مراجعة ${item.name_ar}`}
                        placeholder="سبب التعطيل أو نتيجة المراجعة"
                        className="w-full min-w-56 rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                      />
                    </td>
                    <td className="p-3">
                      <span className={`rounded-full px-2.5 py-1 text-[10px] font-bold ${
                        item.is_active
                          ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200"
                          : "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200"
                      }`}>
                        {item.is_active ? "مفعّلة" : "معطّلة"}
                      </span>
                    </td>
                    <td className="p-3">
                      <button
                        type="button"
                        disabled={isSaving}
                        onClick={() => saveHospital(item)}
                        className="rounded-lg bg-slate-700 px-3 py-2 text-[11px] font-bold text-white hover:bg-slate-800 disabled:opacity-50 dark:bg-slate-600 dark:hover:bg-slate-500"
                      >
                        {isSaving ? "جارٍ الحفظ..." : "حفظ المراجعة"}
                      </button>
                      <button
                        type="button"
                        disabled={isSaving}
                        onClick={() => saveHospital(item, !item.is_active)}
                        className={`mt-2 rounded-lg px-3 py-2 text-[11px] font-bold text-white disabled:opacity-50 ${
                          item.is_active
                            ? "bg-rose-600 hover:bg-rose-700"
                            : "bg-emerald-600 hover:bg-emerald-700"
                        }`}
                      >
                        {item.is_active ? "تعطيل" : "تفعيل"}
                      </button>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
