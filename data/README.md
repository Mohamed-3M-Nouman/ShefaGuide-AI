# Hospital directory data

`egypt_hospitals.json` is the application's runtime directory of Egyptian
OpenStreetMap objects tagged as hospitals. It is community-contributed map data,
not an official Ministry of Health directory, and the records have not been
independently verified. Names, classifications, emergency tags, and phone
numbers can be incomplete or out of date.

Run `python scripts/enrich_hospitals.py` from the repository root to fetch a
fresh Overpass extract, retain the raw responses in `osm_hospitals_raw.json`,
and enrich/merge the existing directory. `--dry-run` previews the report without
replacing the official directory; `--use-raw-snapshot` repeats a merge from the
saved response for reproducibility. The importer keeps OSM object links and
tags for traceability. Pharmacies, veterinary facilities, individual
doctor/dentist records, and unnamed clinics are excluded. Records tagged as a
clinic or `healthcare=centre` are accepted only when a primary name explicitly
contains `مستشفى`, `مستشفي`, or `Hospital`. Diagnostic laboratories and
radiology centers without an explicit hospital name are excluded. Records
also need a clear source name and coordinates inside the configured Egypt
bounds.

Governorates are assigned from address tags, then the OSM administrative
boundary geometry; the fallback is the centroid computed from those boundaries.
Duplicate matching uses the OSM object identity or similar normalized names
within 250 meters. Distance alone does not merge differently named records:
the source currently has many unrelated facilities close together, so doing so
would remove genuine hospitals. The richer matching record is used while
existing directory classifications and specialties are preserved.

The JSON file is the hospital catalog used by the backend. PostgreSQL does not
store a second copy of this catalog; it stores only admin review overrides for
hospital IDs. This avoids two conflicting sources of truth.

`import_osm_hospitals.mjs` is a standalone candidate snapshot tool and writes
only `osm_hospitals_snapshot.json`; it no longer replaces the app directory.

Phone numbers are included only when present in the source; a missing number
must remain missing rather than be replaced with a guessed number. Specialty
and emergency matching likewise use only explicit source tags or clearly
specialized names. Untagged records are not assumed to provide a particular
specialty or emergency service. Distances shown by the app are approximate
straight-line distances, not driving distances or travel times.

The directory and raw snapshot are distributed under the Open Database License
(ODbL) 1.0. Attribute the data as **© OpenStreetMap contributors** and link to
<https://www.openstreetmap.org/copyright>.
