import assert from "node:assert/strict";
import test from "node:test";

import { mapHospital, mergeDuplicateRecords, query } from "./import_osm_hospitals.mjs";

function hospital({
  id,
  name_ar,
  name_en = null,
  lat = 30,
  lng = 31,
  source_location_kind = "point",
}) {
  return {
    id,
    name_ar,
    name_en,
    lat,
    lng,
    phone: null,
    emergency: null,
    specialties: [],
    source_url: `https://www.openstreetmap.org/${id}`,
    source_location_kind,
    source_records: [{ id }],
  };
}

test("merges Arabic and English names for the same National Bank hospital", () => {
  const merged = mergeDuplicateRecords([
    hospital({
      id: "osm-node-1",
      name_ar: "مستشفى البنك الأهلي",
      lat: 30,
      lng: 31,
    }),
    hospital({
      id: "osm-way-2",
      name_ar: "El Ahly Bank Hospital",
      name_en: "El Ahly Bank Hospital",
      lat: 30.00008,
      lng: 31,
      source_location_kind: "geometry_center",
    }),
  ]);

  assert.equal(merged.length, 1);
  assert.equal(merged[0].name_ar, "مستشفى البنك الأهلي");
  assert.equal(merged[0].name_en, "El Ahly Bank Hospital");
  assert.equal(merged[0].source_records.length, 2);
});

test("normalizes Arabic spelling variants and semicolon-separated aliases", () => {
  const merged = mergeDuplicateRecords([
    hospital({
      id: "osm-node-3",
      name_ar: "مستشفي السادات العام",
    }),
    hospital({
      id: "osm-way-4",
      name_ar: "مستشفى السادات العام",
      lat: 30.0001,
      source_location_kind: "geometry_center",
    }),
    hospital({
      id: "osm-relation-5",
      name_ar: "مستشفى السلام;مستشفى السلام الدولى",
      name_en: "Salam Hospital;As-Salam International Hospital",
      lat: 30.01,
    }),
    hospital({
      id: "osm-way-6",
      name_ar: "مستشفى السلام الدولي",
      name_en: "As-Salam International Hospital",
      lat: 30.0101,
      source_location_kind: "geometry_center",
    }),
  ]);

  assert.equal(merged.length, 2);
  assert.equal(merged[0].source_records.length, 2);
  assert.equal(merged[1].source_records.length, 2);
});

test("does not merge nearby unrelated hospitals or distant branches", () => {
  const merged = mergeDuplicateRecords([
    hospital({
      id: "osm-node-7",
      name_ar: "مستشفى البنك الأهلي",
    }),
    hospital({
      id: "osm-node-8",
      name_ar: "مستشفى السلام",
      lat: 30.00001,
    }),
    hospital({
      id: "osm-node-9",
      name_ar: "El Ahly Bank Hospital",
      lat: 30.02,
    }),
  ]);

  assert.equal(merged.length, 3);
});

test("queries all explicit hospital classification tags", () => {
  assert.match(query, /amenity.*hospital/);
  assert.match(query, /healthcare.*hospital/);
  assert.match(query, /building.*hospital/);
});

test("accepts an explicitly tagged hospital building but rejects a clinic", () => {
  const hospitalBuilding = mapHospital({
    type: "node",
    id: 10,
    lat: 30,
    lon: 31,
    tags: { name: "Hospital Building", building: "hospital" },
  });
  const conflictingClinic = mapHospital({
    type: "node",
    id: 11,
    lat: 30,
    lon: 31,
    tags: {
      name: "Clinic in hospital building",
      building: "hospital",
      healthcare: "clinic",
    },
  });

  assert.equal(hospitalBuilding?.name_ar, "Hospital Building");
  assert.equal(conflictingClinic, null);
});

test("rejects pharmacies and veterinary facilities even when tagged as hospitals", () => {
  const arabicPharmacy = mapHospital({
    type: "node",
    id: 12,
    lat: 30,
    lon: 31,
    tags: {
      name: "صيدلية الشوا - Elshawwa Pharmacy",
      amenity: "صيدلية",
      healthcare: "hospital",
      "healthcare:speciality": "phrmacy",
    },
  });
  const misspelledPharmacy = mapHospital({
    type: "node",
    id: 13,
    lat: 30,
    lon: 31,
    tags: {
      name: "Pharmancy",
      amenity: "hospital",
      healthcare: "hospital",
    },
  });
  const veterinaryHospital = mapHospital({
    type: "node",
    id: 14,
    lat: 30,
    lon: 31,
    tags: {
      name: "German Veterinary Hospital Egypt",
      amenity: "hospital",
      healthcare: "hospital",
    },
  });

  assert.equal(arabicPharmacy, null);
  assert.equal(misspelledPharmacy, null);
  assert.equal(veterinaryHospital, null);
});
