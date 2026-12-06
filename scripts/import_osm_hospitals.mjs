import { writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const hospitalsPath = path.join(root, "data", "osm_hospitals_snapshot.json");
const metadataPath = path.join(root, "data", "osm_hospitals_snapshot.metadata.json");
const query = [
  "[out:json][timeout:120];",
  'area["ISO3166-1"="EG"][admin_level=2]->.eg;',
  "(",
  'nwr["amenity"="hospital"](area.eg);',
  'nwr["healthcare"="hospital"](area.eg);',
  'nwr["building"="hospital"](area.eg);',
  ");",
  "out center tags;",
].join("");
const endpoints = [
  "https://overpass-api.de/api/interpreter",
  "https://overpass.kumi.systems/api/interpreter",
];
const nonHospitalHealthcare = new Set([
  "clinic",
  "doctor",
  "dentist",
  "pharmacy",
  "phrmacy",
  "pharmecy",
  "pharmancy",
  "farmacy",
  "farmecy",
  "drugstore",
  "chemist",
  "صيدلية",
  "veterinary",
  "veterinarian",
  "vet",
  "veterinary_clinic",
  "animal_hospital",
  "animal_shelter",
  "pet",
  "pet_clinic",
  "pet_grooming",
  "health_post",
  "physiotherapist",
]);
const nonHospitalAmenities = new Set([
  "clinic",
  "doctors",
  "doctor",
  "dentist",
  "pharmacy",
  "phrmacy",
  "pharmecy",
  "pharmancy",
  "farmacy",
  "farmecy",
  "drugstore",
  "chemist",
  "صيدلية",
  "veterinary",
  "veterinarian",
  "vet",
  "veterinary_clinic",
  "animal_hospital",
  "animal_shelter",
  "pet",
]);
const nonHospitalShops = new Set(["chemist", "drugstore", "pet", "pet_grooming"]);
const nonHospitalName = /(?:عياد[هة]|وحدة\s+صحية|مركز\s+صحي|\bclinics?\b|\boutpatient\b)/iu;
const nonHospitalFacilityName =
  /(?:صيدلي[هة]|pharm\w*|phrmacy|farmecy|farmacy|veterinar\w*|\bvet\b|بيطر|animal\s+(?:hospital|clinic|shelter)|pet\s+(?:hospital|clinic|shop))/iu;

function clean(value) {
  return typeof value === "string" ? value.trim() : "";
}

function containsArabic(value) {
  return /\p{Script=Arabic}/u.test(clean(value));
}

function parseEmergency(value) {
  const normalized = clean(value).toLowerCase();
  if (["yes", "true", "1", "24/7", "24_7"].includes(normalized)) return true;
  if (["no", "false", "0"].includes(normalized)) return false;
  return null;
}

function getCoordinates(element) {
  const coordinates = element.type === "node" ? element : element.center;
  const lat = Number(coordinates?.lat);
  const lng = Number(coordinates?.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;
  return { lat, lng };
}

function mapHospital(element) {
  const tags = element.tags ?? {};
  const nameAr = clean(tags["name:ar"]) || clean(tags.name) || clean(tags["name:en"]);
  const coordinates = getCoordinates(element);
  if (!nameAr || !coordinates) return null;
  const healthcare = clean(tags.healthcare).toLowerCase().replaceAll("-", "_");
  const amenity = clean(tags.amenity).toLowerCase().replaceAll("-", "_");
  const building = clean(tags.building).toLowerCase().replaceAll("-", "_");
  const healthcareSpecialities = clean(tags["healthcare:speciality"])
    .toLowerCase()
    .split(/[;,|]/)
    .map((value) => value.trim().replaceAll("-", "_"))
    .filter(Boolean);
  const facilityNames = Object.entries(tags)
    .filter(
      ([key]) =>
        key === "name" ||
        key.startsWith("name:") ||
        ["alt_name", "official_name", "short_name"].includes(key)
    )
    .map(([, value]) => clean(value))
    .filter(Boolean);
  const hasNonHospitalClassification =
    nonHospitalAmenities.has(amenity) ||
    nonHospitalHealthcare.has(healthcare) ||
    nonHospitalShops.has(clean(tags.shop).toLowerCase()) ||
    healthcareSpecialities.some(
      (specialty) =>
        nonHospitalHealthcare.has(specialty) ||
        nonHospitalAmenities.has(specialty) ||
        nonHospitalShops.has(specialty)
    );
  if (
    (amenity !== "hospital" &&
      healthcare !== "hospital" &&
      building !== "hospital") ||
    hasNonHospitalClassification ||
    nonHospitalName.test(nameAr) ||
    nonHospitalName.test(clean(tags.name)) ||
    [nameAr, ...facilityNames].some((name) =>
      nonHospitalFacilityName.test(name)
    )
  ) {
    return null;
  }

  const address = clean(tags["addr:full"]) || [
    tags["addr:street"],
    tags["addr:place"],
    tags["addr:suburb"],
    tags["addr:city"],
    tags["addr:state"],
  ]
    .map(clean)
    .filter(Boolean)
    .join("، ");
  const specialties = clean(tags["healthcare:speciality"])
    .split(/[;,|]/)
    .map((value) => value.trim().toLowerCase())
    .filter(Boolean);

  return {
    id: `osm-${element.type}-${element.id}`,
    name_ar: nameAr,
    name_en:
      clean(tags["name:en"]) ||
      (!containsArabic(tags.name) ? clean(tags.name) : "") ||
      null,
    governorate_ar: clean(tags["addr:province"]) || clean(tags["addr:state"]) || null,
    address_ar: address || null,
    type_ar: "مستشفى وفق تصنيف OpenStreetMap",
    phone: clean(tags.phone) || clean(tags["contact:phone"]) || null,
    lat: coordinates.lat,
    lng: coordinates.lng,
    emergency: parseEmergency(tags.emergency),
    specialties,
    source: "OpenStreetMap",
    source_url: `https://www.openstreetmap.org/${element.type}/${element.id}`,
    source_location_kind: element.type === "node" ? "point" : "geometry_center",
    source_tags: tags,
    source_records: [
      {
        type: element.type,
        id: element.id,
        url: `https://www.openstreetmap.org/${element.type}/${element.id}`,
        tags,
      },
    ],
  };
}

function normalizedName(record) {
  const names = [record.name_ar, record.name_en]
    .flatMap((value) => clean(value).split(/[;,|]/))
    .map((value) =>
      value
        .normalize("NFKC")
        .toLowerCase()
        .replace(/\p{M}/gu, "")
        .replace(/[أإآٱ]/gu, "ا")
        .replace(/ى/gu, "ي")
        .replace(/ة/gu, "ه")
        .replace(/[^\p{L}\p{N}]/gu, "")
    )
    .filter(Boolean);
  const aliases = new Set(names);
  if (
    names.some(
      (name) =>
        (name.includes("بنك") && name.includes("اهلي")) ||
        (name.includes("bank") && /ahly|ahli/.test(name)) ||
        name.includes("nationalbankofegypt") ||
        name === "nbe" ||
        name.startsWith("nbehospital")
    )
  ) {
    aliases.add("nationalbankofegypthospital");
  }
  if (
    names.some(
      (name) =>
        (name.includes("سلام") && name.includes("دولي")) ||
        /assalam.*international|salam.*international/.test(name)
    )
  ) {
    aliases.add("assalaminternationalhospital");
  }
  return [...aliases];
}

function distanceKm(first, second) {
  const radians = (value) => (value * Math.PI) / 180;
  const lat1 = radians(first.lat);
  const lat2 = radians(second.lat);
  const deltaLat = lat2 - lat1;
  const deltaLng = radians(second.lng - first.lng);
  const a =
    Math.sin(deltaLat / 2) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(deltaLng / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

function mergeDuplicateRecords(records) {
  const groups = [];
  for (const record of records) {
    const recordNames = normalizedName(record);
    const group = groups.find((candidate) => {
      const namesMatch = recordNames.some((name) =>
        normalizedName(candidate).includes(name)
      );
      return namesMatch && distanceKm(candidate, record) <= 0.3;
    });
    if (!group) {
      groups.push(record);
      continue;
    }

    const sources = [...group.source_records, ...record.source_records];
    const point =
      [group, record].find(
        (candidate) => candidate.source_location_kind === "point"
      ) || group;
    const arabicName = [group.name_ar, record.name_ar].find(containsArabic);
    const phoneNumbers = [...new Set([group.phone, record.phone].filter(Boolean))];
    const emergencyValues = new Set(
      [group.emergency, record.emergency].filter((value) => value !== null)
    );
    const emergency =
      emergencyValues.size === 1 ? [...emergencyValues][0] : null;

    Object.assign(group, {
      id: point.id,
      name_ar: arabicName || group.name_ar,
      name_en: group.name_en || record.name_en,
      governorate_ar: group.governorate_ar || record.governorate_ar,
      address_ar: group.address_ar || record.address_ar,
      phone: phoneNumbers.length ? phoneNumbers.join("; ") : null,
      lat: point.lat,
      lng: point.lng,
      emergency,
      specialties: [...new Set([...group.specialties, ...record.specialties])],
      source_url: point.source_url,
      source_location_kind: point.source_location_kind,
      source_records: sources,
    });
  }
  return groups;
}

async function main() {
  let payload = null;
  let queryEndpoint = "";
  let lastError = null;
  for (const candidateEndpoint of endpoints) {
    try {
      const url = `${candidateEndpoint}?data=${encodeURIComponent(query)}`;
      const response = await fetch(url, {
        headers: { "User-Agent": "ShefaGuide-AI OSM hospital data importer" },
        signal: AbortSignal.timeout(180_000),
      });
      const body = await response.text();
      if (!response.ok) {
        throw new Error(
          `Overpass request failed (${response.status}): ${body.slice(0, 500)}`
        );
      }

      const candidatePayload = JSON.parse(body);
      if (candidatePayload.remark || !Array.isArray(candidatePayload.elements)) {
        throw new Error(
          `Overpass returned an incomplete response: ${candidatePayload.remark ?? "missing elements"}`
        );
      }
      payload = candidatePayload;
      queryEndpoint = candidateEndpoint;
      break;
    } catch (error) {
      lastError = error;
      console.warn(`Overpass endpoint failed (${candidateEndpoint}): ${error.message}`);
    }
  }
  if (!payload) {
    throw new Error(`All Overpass endpoints failed: ${lastError?.message ?? "unknown error"}`);
  }

  const uniqueElements = [
    ...new Map(
      payload.elements.map((element) => [`${element.type}/${element.id}`, element])
    ).values(),
  ];
  const mappedRecords = uniqueElements
    .map(mapHospital)
    .filter(Boolean)
    .sort((left, right) => left.id.localeCompare(right.id));
  const records = mergeDuplicateRecords(mappedRecords).sort((left, right) =>
    left.id.localeCompare(right.id)
  );
  if (records.length === 0) {
    throw new Error("Overpass returned no named hospitals with valid coordinates; existing files were not changed.");
  }

  const retrievedAt = new Date().toISOString();
  const metadata = {
    source: "OpenStreetMap",
    source_url: "https://www.openstreetmap.org/",
    query_endpoint: queryEndpoint,
    retrieved_at: retrievedAt,
    license: "Open Data Commons Open Database License (ODbL) 1.0",
    license_url: "https://opendatacommons.org/licenses/odbl/1-0/",
    attribution: "© OpenStreetMap contributors",
    query,
    source_objects_total: payload.elements.length,
    source_objects_unique: uniqueElements.length,
    named_hospitals_before_deduplication: mappedRecords.length,
    records_total: records.length,
    duplicate_objects_merged: mappedRecords.length - records.length,
    records_with_phone: records.filter((record) => record.phone).length,
    records_with_specialties: records.filter((record) => record.specialties.length > 0).length,
    records_with_emergency_tag: records.filter((record) => record.emergency !== null).length,
    records_with_emergency_yes: records.filter((record) => record.emergency === true).length,
    records_with_emergency_no: records.filter((record) => record.emergency === false).length,
    independently_verified: false,
  };

  await writeFile(hospitalsPath, `${JSON.stringify(records, null, 2)}\n`, "utf8");
  await writeFile(metadataPath, `${JSON.stringify(metadata, null, 2)}\n`, "utf8");
  console.log(
    `Staged ${records.length} named OSM hospitals in ${hospitalsPath}; ` +
      `${metadata.records_with_phone} have a listed phone, ` +
      `${metadata.records_with_specialties} have specialty tags, and ` +
      `${metadata.records_with_emergency_tag} have an explicit emergency tag.`
  );
}

export { mapHospital, mergeDuplicateRecords, normalizedName, distanceKm, query };

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
