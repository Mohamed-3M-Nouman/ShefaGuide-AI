/**
 * Resilient on-demand browser geolocation helper for desktop & mobile browsers.
 *
 * Uses a two-stage strategy:
 *   1. Fast OS/Wi-Fi/cached fix (`enableHighAccuracy: false`, 10s timeout, 5 min cache)
 *      to avoid Windows desktop GPS hardware timeouts (`code === 3`).
 *   2. High-accuracy retry (`enableHighAccuracy: true`, 15s timeout) only if Stage 1
 *      fails with `POSITION_UNAVAILABLE` (2) or `TIMEOUT` (3) — never retries on
 *      `PERMISSION_DENIED` (1).
 */

export const EGYPT_GOVERNORATE_COORDS = [
  { id: "cairo", label: "القاهرة", latitude: 30.0444, longitude: 31.2357 },
  { id: "giza", label: "الجيزة", latitude: 30.0131, longitude: 31.2089 },
  { id: "alexandria", label: "الإسكندرية", latitude: 31.2001, longitude: 29.9187 },
  { id: "qalyubia", label: "القليوبية", latitude: 30.4660, longitude: 31.1848 },
  { id: "dakahlia", label: "الدقهلية (المنصورة)", latitude: 31.0409, longitude: 31.3785 },
  { id: "sharqia", label: "الشرقية (الزقازيق)", latitude: 30.5877, longitude: 31.5020 },
  { id: "gharbia", label: "الغربية (طنطا)", latitude: 30.7865, longitude: 31.0004 },
  { id: "menoufia", label: "المنوفية (شبين الكوم)", latitude: 30.5526, longitude: 31.0101 },
  { id: "beheira", label: "البحيرة (دمنهور)", latitude: 31.0341, longitude: 30.4682 },
  { id: "kafr_el_sheikh", label: "كفر الشيخ", latitude: 31.1107, longitude: 30.9388 },
  { id: "damietta", label: "دمياط", latitude: 31.4175, longitude: 31.8144 },
  { id: "port_said", label: "بورسعيد", latitude: 31.2653, longitude: 32.3019 },
  { id: "ismailia", label: "الإسماعيلية", latitude: 30.5965, longitude: 32.2715 },
  { id: "suez", label: "السويس", latitude: 29.9668, longitude: 32.5498 },
  { id: "fayoum", label: "الفيوم", latitude: 29.3084, longitude: 30.8428 },
  { id: "beni_suef", label: "بني سويف", latitude: 29.0661, longitude: 31.0994 },
  { id: "minya", label: "المنيا", latitude: 28.0871, longitude: 30.7618 },
  { id: "assiut", label: "أسيوط", latitude: 27.1809, longitude: 31.1837 },
  { id: "sohag", label: "سوهاج", latitude: 26.5569, longitude: 31.6948 },
  { id: "qena", label: "قنا", latitude: 26.1551, longitude: 32.7160 },
  { id: "luxor", label: "الأقصر", latitude: 25.6872, longitude: 32.6396 },
  { id: "aswan", label: "أسوان", latitude: 24.0889, longitude: 32.8998 },
  { id: "red_sea", label: "البحر الأحمر (الغردقة)", latitude: 27.2579, longitude: 33.8116 },
  { id: "matrouh", label: "مطروح", latitude: 31.3543, longitude: 27.2373 },
  { id: "north_sinai", label: "شمال سيناء (العريش)", latitude: 31.1321, longitude: 33.8033 },
  { id: "south_sinai", label: "جنوب سيناء (شرم الشيخ)", latitude: 27.9158, longitude: 34.3300 },
  { id: "new_valley", label: "الوادي الجديد (الخارجة)", latitude: 25.4390, longitude: 30.5586 },
];

function getPositionOnce(options) {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(resolve, reject, options);
  });
}

/**
 * Request the user's current coordinates on demand with automatic desktop-safe fallback.
 * @returns {Promise<{ latitude: number, longitude: number }>}
 */
export async function requestBrowserLocation() {
  if (typeof navigator === "undefined" || !navigator.geolocation) {
    const err = new Error("Geolocation unsupported");
    err.code = 0;
    throw err;
  }

  try {
    const pos = await getPositionOnce({
      enableHighAccuracy: false,
      timeout: 10000,
      maximumAge: 300000,
    });
    return {
      latitude: Number(pos.coords.latitude.toFixed(6)),
      longitude: Number(pos.coords.longitude.toFixed(6)),
    };
  } catch (firstError) {
    if (firstError?.code === 1) {
      throw firstError;
    }
    const pos = await getPositionOnce({
      enableHighAccuracy: true,
      timeout: 15000,
      maximumAge: 600000,
    });
    return {
      latitude: Number(pos.coords.latitude.toFixed(6)),
      longitude: Number(pos.coords.longitude.toFixed(6)),
    };
  }
}
