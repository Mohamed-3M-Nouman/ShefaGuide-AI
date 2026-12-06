import { useEffect, useState } from "react";
import { useApp } from "../context/appContext";
import { fetchAdminUsers, updateAdminUserRole } from "../services/api";

function formatCreatedAt(isoString) {
  if (!isoString) return "—";
  try {
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) return String(isoString);
    return date.toLocaleDateString("ar-EG", {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  } catch {
    return String(isoString);
  }
}

export default function AdminUserManagement() {
  const { authUser } = useApp();
  const [users, setUsers] = useState([]);
  const [query, setQuery] = useState("");
  const [savingIds, setSavingIds] = useState(() => new Set());
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState("");
  const [feedback, setFeedback] = useState("");

  async function loadUsers() {
    setIsLoading(true);
    setError("");
    try {
      const result = await fetchAdminUsers();
      setUsers(Array.isArray(result?.items) ? result.items : []);
    } catch (requestError) {
      setError(requestError?.message || "تعذر تحميل قائمة المستخدمين.");
    } finally {
      setIsLoading(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    async function init() {
      setIsLoading(true);
      try {
        const result = await fetchAdminUsers();
        if (!cancelled) {
          setUsers(Array.isArray(result?.items) ? result.items : []);
          setError("");
        }
      } catch (requestError) {
        if (!cancelled) {
          setError(requestError?.message || "تعذر تحميل قائمة المستخدمين.");
        }
      } finally {
        if (!cancelled) setIsLoading(false);
      }
    }
    init();
    return () => {
      cancelled = true;
    };
  }, []);

  async function handleRoleChange(user, nextRole) {
    setSavingIds((previous) => new Set(previous).add(user.id));
    setError("");
    setFeedback("");
    try {
      const updated = await updateAdminUserRole(user.id, nextRole);
      setUsers((previous) =>
        previous.map((item) => (item.id === user.id ? updated : item))
      );
      setFeedback(
        nextRole === "admin"
          ? `تمت ترقية ${updated.name} إلى مشرف (Admin) بنجاح.`
          : `تمت إعادة ${updated.name} إلى مريض (Patient) بنجاح.`
      );
    } catch (requestError) {
      setError(requestError?.message || "تعذر تحديث صلاحية المستخدم.");
    } finally {
      setSavingIds((previous) => {
        const next = new Set(previous);
        next.delete(user.id);
        return next;
      });
    }
  }

  const normalizedQuery = query.trim().toLowerCase();
  const filteredUsers = normalizedQuery
    ? users.filter(
        (user) =>
          String(user.name || "").toLowerCase().includes(normalizedQuery) ||
          String(user.email || "").toLowerCase().includes(normalizedQuery)
      )
    : users;

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-900">
        <div>
          <h2 className="text-base font-extrabold text-slate-900 dark:text-white">
            إدارة المستخدمين والصلاحيات
          </h2>
          <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
            عرض الحسابات المسجلة وترقية المستخدمين أو إرجاعهم لصلاحية المريض.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="ابحث بالاسم أو البريد الإلكتروني..."
            aria-label="بحث في المستخدمين"
            className="w-60 rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs text-slate-800 outline-none focus:border-[#0D9488] dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
          />
          <button
            type="button"
            onClick={loadUsers}
            disabled={isLoading}
            className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-bold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 cursor-pointer"
          >
            {isLoading ? "جاري التحميل..." : "🔄 تحديث"}
          </button>
        </div>
      </div>

      {error && (
        <p
          role="alert"
          className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs font-bold text-rose-800 dark:border-rose-900 dark:bg-rose-950/60 dark:text-rose-200"
        >
          ⚠️ {error}
        </p>
      )}

      {feedback && (
        <p
          role="status"
          aria-live="polite"
          className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs font-bold text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-200"
        >
          ✓ {feedback}
        </p>
      )}

      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs dark:border-slate-800 dark:bg-slate-900">
        {isLoading ? (
          <div className="p-8 text-center text-xs font-semibold text-slate-500 dark:text-slate-400">
            جاري تحميل قائمة المستخدمين...
          </div>
        ) : filteredUsers.length === 0 ? (
          <div className="p-8 text-center text-xs font-semibold text-slate-500 dark:text-slate-400">
            لا توجد حسابات مطابقة للبحث الحالي.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-start text-xs">
              <thead className="border-b border-slate-200 bg-slate-50 text-slate-600 dark:border-slate-800 dark:bg-slate-800/70 dark:text-slate-300">
                <tr>
                  <th className="px-4 py-3 font-bold">الاسم</th>
                  <th className="px-4 py-3 font-bold">البريد الإلكتروني</th>
                  <th className="px-4 py-3 font-bold">الصلاحية</th>
                  <th className="px-4 py-3 font-bold">تاريخ التسجيل</th>
                  <th className="px-4 py-3 font-bold">الإجراء</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                {filteredUsers.map((user) => {
                  const isSelf = authUser?.id != null && user.id === authUser.id;
                  const isUserAdmin = user.role === "admin";
                  const isSaving = savingIds.has(user.id);
                  const nextRole = isUserAdmin ? "patient" : "admin";
                  return (
                    <tr
                      key={user.id}
                      className="hover:bg-slate-50/70 dark:hover:bg-slate-800/40"
                    >
                      <td className="px-4 py-3 font-bold text-slate-900 dark:text-white">
                        <div className="flex items-center gap-2">
                          <span>{user.name}</span>
                          {isSelf && (
                            <span className="rounded-md bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                              أنت
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="font-en px-4 py-3 text-slate-600 dark:text-slate-300" dir="ltr">
                        {user.email}
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`font-en inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-bold ${
                            isUserAdmin
                              ? "bg-indigo-100 text-[#4F46E5] dark:bg-indigo-950/70 dark:text-indigo-300"
                              : "bg-teal-100 text-[#0D9488] dark:bg-teal-950/70 dark:text-teal-300"
                          }`}
                        >
                          {isUserAdmin ? "Admin" : "Patient"}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-slate-500 dark:text-slate-400">
                        {formatCreatedAt(user.created_at)}
                      </td>
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          disabled={isSaving || (isSelf && isUserAdmin)}
                          onClick={() => handleRoleChange(user, nextRole)}
                          className={`rounded-xl px-3 py-1.5 text-[11px] font-bold transition-colors cursor-pointer disabled:cursor-not-allowed disabled:opacity-50 ${
                            isUserAdmin
                              ? "border border-amber-300 bg-amber-50 text-amber-900 hover:bg-amber-100 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200"
                              : "bg-[#4F46E5] text-white hover:bg-indigo-700"
                          }`}
                        >
                          {isSaving
                            ? "جاري الحفظ..."
                            : isSelf && isUserAdmin
                              ? "حسابك الحالي"
                              : isUserAdmin
                                ? "إرجاع إلى مريض"
                                : "ترقية إلى مشرف"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
