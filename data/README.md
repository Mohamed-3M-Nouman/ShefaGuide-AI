# Hospital directory data

`egypt_hospitals.json` is a snapshot of named Egyptian OpenStreetMap objects
tagged `amenity=hospital`, `healthcare=hospital`, or `building=hospital`. It is
community-contributed map data, not an official Ministry of Health directory,
and the records have not been independently verified. Names, classifications,
emergency tags, and phone numbers can be incomplete or out of date.

The importer preserves the OpenStreetMap object link and tags for traceability.
Explicitly tagged clinics and health units are excluded. Objects with matching
normalized names, known Arabic/English aliases, and locations within 300 meters
are consolidated while retaining their source objects. Proximity alone never
merges differently named facilities.
Phone numbers are included only when present in the source; a missing number
must remain missing rather than be replaced with a guessed number. Specialty
and emergency matching likewise use only explicit source tags or clearly
specialized names. Untagged records are not assumed to provide a particular
specialty or emergency service. Distances shown by the app are approximate
straight-line distances, not driving distances or travel times.

To refresh the snapshot, run `node scripts/import_osm_hospitals.mjs`. The
snapshot and its metadata are distributed under the Open Database License
(ODbL) 1.0. Attribute the data as **© OpenStreetMap contributors** and link to
<https://www.openstreetmap.org/copyright>.
