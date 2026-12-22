# SSplayer portable routine v1

New delivery filenames use `PROJECT_ROUTINE_YYMMDDx.ssroutine`, with the manifest's exact `revisionLabel` in the last segment. Legacy packages can have a numeric filename. PROJECT uses 2–16 ASCII uppercase letters or digits and starts with a letter. ROUTINE is a positive number or a short uppercase release code with optional internal hyphens. The manifest carries the identity when the external file is renamed.

## Container

Eight ASCII bytes SSRT0001, a four-byte unsigned big-endian JSON length, then the UTF-8 JSON manifest. The rest consists of raw file bytes in the order recorded below. There is no compression, executable metadata, encryption or file-system path in the format. Ordinary archive apps cannot expand it as a ZIP. A program implementing the format can read the payloads. SHA-256 checks content integrity against the manifest, while publisher trust and contribution approval are established outside the format.

Manifest length is at most 4 MiB. The total file is at most 12 GiB. Each asset declares lowercase ext, exact positive bytes, and lowercase whole-file sha256. Files are ordered by the music array, then optional video, PDF, cover and class-templates.json. Missing assets consume no bytes. Approved analysis refers only to the exact media bound into the same manifest.

| Field | Meaning |
| --- | --- |
| schemaVersion | Integer 1 |
| program, routine, revision | Package identity |
| revisionLabel | Build date and lowercase edition letters, for example `261210a`. Required for new deliveries. Older manifests may omit it. The numeric `revision` still determines updates. |
| music[].scoreClock | A measured positive recording lead-in of at most 30 seconds. Package cue times are already in playback seconds. |
| music[].sourceScoreClock | Authoring evidence for a measured tempo change. Mutually exclusive with scoreClock. Only the review uses the printed clock. Do not convert package cues again. |
| music[].scoreVariant | Reviewed printed version label when the actual App recording variant differs from the printed score. Native recordings bind catalogTrackID. Custom arrangements keep the source-verified primary or alternative recording for the class slot. Include the matching source function and PDF; use classDurationMinutes for the actual recording edition where applicable. |
| music[].scoreTimeCorrections | Specific misread times checked against the original physical page, recording and final actions. See [review examples](coach-reading.md). |
| music[].chapter.clockAnchors | Optional reviewed mapping for the full music recording. Each anchor links its music time to whole-video time. |
| music[].chapter.partialClockAnchors | Optional reviewed mapping for a proper subset of the music recording. Only the time between its reviewed endpoints can drive video action controls. |
| music[].cues[].musicPhraseCounts | Ordered printed music phrases, for example `["4x8","4x8"]`. The compatible music text ends with the same values on a separate line. |
| projectName, routineName | Optional display names confirmed by the creator. New custom projects and routines use them when available. |
| projectAppearance | Optional icon and color for creating a custom project. Either field can be omitted. |
| credit | Optional contributor credit, at most 128 UTF-8 bytes |
| releaseDate | Optional confirmed YYYY, YYYYQn, YYYY-MM or YYYY-MM-DD |
| cyclingLayout | Optional timeline presentation. Use `load-tempo` for SPRINT and `resistance-pace-intensity` for RPM. Existing SPRINT and RPM packages can omit it. |
| music[].timelineLayout | Optional recording-level layout. `continuous` keeps source groups in one list. `block-cards` uses the authored block boundaries as cards. |
| music | 1–128 entries containing section, variant, optional catalogTrackID and title, asset, and duration in seconds |
| video | Optional asset and duration in seconds |
| pdf | Optional asset and physical pageCount |
| cover | Optional JPG or PNG asset |

Music accepts AAC, AIFF, FLAC, M4A, MP3 and WAV. Video accepts MP4, M4V and MOV. Supported video/audio codecs also depend on the device. Per-asset limits are 384 MiB music, 8 GiB video, 64 MiB PDF, and 8 MiB cover.

## Music and analysis

- section is T followed by a positive integer through 128 and an optional A–Z suffix for split sections. Normal values of variant are standard, alternative and bonus. The app validates native catalogue slots from the release, section, variant and any explicit catalogTrackID. Other projects are created in the user's custom projects.
- A chapter has start, end and evidence on the whole-video clock. The audioMatched evidence class requires a unit-rate window that spans the complete recording within 0.25 seconds. Other accepted evidence classes are visuallyConfirmed and approximate. Omit a chapter to leave it unresolved.
- A `visuallyConfirmed` chapter can declare either `clockAnchors` for the full recording or `partialClockAnchors` for a verified continuous interval. Both use 2–64 finite `{trackTime, videoTime}` pairs in seconds, strictly increasing on both clocks. The slopes between pairs can differ when the teaching actions support them. Full mapping starts at music time 0 and chapter start, and ends at music duration and chapter end. A partial mapping stays within the music and chapter bounds and omits part of the music at the beginning, end, or both. The first and last pairs define the exact interval. See [clock evidence and acceptance](video-clock.md#播放验收).
- `sourceWithoutChapter` records a checked limitation for one track while keeping its audio and score. Put the evidence on the matching review track. Use `{"reason":"supplementaryOutro","pdfPage":7}` when the original track list identifies the title as a supplementary outro. Use `{"reason":"videoTailTooShort","pdfPage":26,"referenceSection":"T7"}` only when the adjacent standard track has an audio-matched chapter and the remaining video is shorter than the selected recording. If a shorter video edit has a verified clock of its own, record its visible chapter with `visuallyConfirmed` evidence.
- Optional cues contain the finished action timeline ordered by time on the current recording. Each row has time in seconds, 1-based physical page, and the actual action to display. Expand structural repeats and source-supported side changes during authoring. Optional music, counts, repetitions and coaching retain the associated printed information. Optional level has red, green and blue components in [0,1] from the printed PDF. PDF pages and cue times must exist in the associated assets.
- Optional `cycling` holds single-line source values. RPM uses `resistance`, `pace` and `intensity` for its printed Resistance, Pace and PI columns. SPRINT uses `resistance` for Load and `pace` for Tempo. Keep the raw notation and English source wording. Write PDF-derived RGB separately in `level`. Keep the matching English compatibility text in `coaching` so older App builds can display the same values inline.
- Optional `actionRows` pairs source CTS values with exact lines in the cue's `action`. Each entry is `{"actionLine": 0, "counts": "8"}`, where `actionLine` is zero-based, includes lines with no count, and must increase. Keep the matching `counts` values in their original order, separated by newlines. Use the mapping only when every count can be placed from the source layout. Older readers can still consume the plain `counts` field.
- A cue can declare `block`, an optional integer from 1 to 128 on the first timed row of a verified block. The marked block numbers and their clocks increase within the recording. Keep all actions sharing that opening clock in one row. A completed repeat can also declare `repeatsBlock` on this same row, pointing to an earlier marked block. The App shows the source once at the block header and reads the authored actions at their signed times. Older packages without these fields remain valid.
- Copy a printed grouping title into `blockTitle` on its marked opening row. For example, `{"time": 18, "page": 7, "block": 1, "blockTitle": "Round 1", "action": "..." }` keeps the heading separate from the lyric and the action. Use one line, at most 68 characters and 240 UTF-8 bytes. Place the optional `timelineLayout` in the reviewed track, beside its approved `cues`. Use `block-cards` only with real block boundaries. Leave the layout and title absent if the source supports only the default presentation.
- Optional `music[].sectionFunction` has a single-line printed function `name` and its 1-based physical PDF `page`. The name is limited to 68 characters and 240 UTF-8 bytes. Include it only with the source PDF after checking the exact recording, variant and any lettered part. The App can use this function for course display and class planning. Rehearsal PDF opening and action times remain separate fields.
- An optional `sectionFunctionReview` on the same track records an independently read PDF label when automatic recognition is inconclusive. It contains `page` (the function's physical source page), `observedHeading` and `recordingBasis`. Explicit contradictions remain blocking.
- Optional pdfPage is the 1-based opening page for that recording, even when cues are unavailable. Use it for source tables containing interval durations and keep the original PDF intact. The App binds it to the exact PDF and recording and preserves a user's manual choice.

Existing package files can omit display names. File names, catalogue matching and review approval continue to use the canonical identity. An existing local project or routine keeps its name. The saved local attribution preference is outside the package. Only the selected public credit can be included.

Add new courses using the same recording roles, source-page references, authored cues, grouping, video clocks and class templates. SSplayer 2.6.2 adds support for the optional recording layout, source block titles and full video clock anchors. Verify partial interval actions, native release dates, and playback source switching on the intended App build. Older App builds fall back to their supported grouping and chapter behavior. A downward migration after the newer App has written the local library needs its own acceptance test.

### Project appearance

`"projectAppearance": {"icon": "cycling", "colorHex": "684EB5"}` supplies visual defaults when SSplayer creates a custom project. The `icon` is a Swift `CustomProjectIcon` raw value, with supported values listed in `confirm-plan --help`. `colorHex` uses six ASCII hex digits without `#`. Omit either field when its source is unclear and omit the object if neither field is available. Existing v1 manifests can omit the object. The package program, association, routine and revision still use the existing identity fields.

Choose the icon using the verified program and training actions in the score. For example, source-confirmed RPM or SPRINT can use `cycling`, dance can use `dance`, and a step class can use `stepAerobics`. Inspect the selected edition cover at a readable size. Use the routine-number ink if it has a recognizable accent, or the intentional backing accent if the number is white, black or neutral. If neither provides a reliable color, use the default by omitting `colorHex`. Review the icon and swatch with the other input decisions. Apply the maker's overrides and use a consistent agreed appearance for packages sharing a project. Recheck a color derived from the cover if the selected artwork changes.

The private plan and review files are local editing inputs. `plan.music` items use `file` for the local source path, optional `pdfPages` for cue extraction, and optional `pdfPage` for a separately verified opening page. An empty `pdfPages` list suppresses ordinary cue extraction. Use it only where the source has no extractable exercise rows. A duration-based exercise table needs the [interval and clock workflow](quality-check.md#分段时长表与曲内时钟). Approve cue rows after comparing the complete actions with the selected source and clock. The generated package contains the portable manifest and selected assets.

## Batch handoff

After reviewing cover and sources, run `ssroutine.py finish` with one or more reviewed plans. Use `ssroutine.py submit` to verify and group packages that already exist. Pass `--workspace` for the current project or `--output-dir` for an explicitly selected destination. Both produce the following layout.

    SSplayer-20261210-xxxxxxxx/
      套路资源包/
        CORE_63_261210a.ssroutine
      SSplayer-20261210-xxxxxxxx.ssfingerprints.json

The batch fingerprint records the delivery name in `displayFilename` and keeps a numeric `filename` identifier for compatibility. It also records the release identity, revision, byte size, complete file SHA-256, manifest SHA-256, and overview image SHA-256. After any media or metadata change, regenerate the fingerprints and review the exact new bytes. Send the unsigned packages and corresponding fingerprint file to the publisher for review. Use the local preview command to keep any visual QA separately.

## Correcting an already shared package

    python3 scripts/ssroutine.py manifest CORE_63_261210a.ssroutine --output review-manifest.json
    python3 scripts/ssroutine.py revise CORE_63_261210a.ssroutine review-manifest.json --revision 261211b --output-dir "/local-work/revised"
    python3 scripts/ssroutine.py submit "/local-work/revised/CORE_63_261211b.ssroutine" --workspace "/current-project"

Between the first two commands, correct the timelines, positions or metadata in `review-manifest.json` against the source. An ordinary revision reuses the original audio, video and PDF byte for byte. Use an explicitly approved `--cover /path/to/artwork.jpg` to change the cover, or `--without-cover` if the creator chooses to omit it.

A revision reuses each packaged recording by its verified payload hash. Rebuild from confirmed originals when restoring recordings altered in an earlier package or choosing a different source. The tool keeps the encoded music packets byte for byte. With an approved image it changes only the cover metadata. After the normal manifest step, use `revise --music-artwork --cover` to repair an existing package. Supply `--hevc-video` to replace an exact source clip with a validated H.265 (hvc1) copy. Mix loudness and peak adjustment belong in SSplayer’s playlist loudness control. Existing manual preparation and notes remain with their recording in SSplayer.

### Class formats

An optional `selectionScope` of `crossRelease` is only for a table whose original score identifies it as a mix-and-match format. Keep its printed slots, even when a numbered role appears twice. Delivery QA reports when the packaged recordings do not fill those slots on their own. It continues to validate each required section and edition.

The optional independent payload `class-templates.json` carries an object with `schemaVersion` set to 1 and a `templates` array. The package manifest binds its bytes with the `classTemplatesFile` descriptor. No device-specific recording IDs are stored. A template can be reused across routines inside its project. Each format has a stable lowercase `key`, display `name`, `minutes`, physical `page`, and ordered `slots`. Each slot lists `sectionNumbers` in the printed order of alternatives. For example `[2, 3]` is one position with two eligible source sections. A separate slot can refer to T5 after T9.

SSplayer 2.5.8 reads an optional `selectionNote` on an individual template. For example, if that option’s format column explicitly says “Includes circuit training”, its note can be `{"source":"Includes circuit training","zhHans":"含循环训练"}`. Use the wording printed on the template’s physical `page`. Both fields are single-line strings of up to 240 UTF-8 bytes. English uses `source`; Simplified Chinese uses `zhHans` when supplied and otherwise displays `source`. Check the column heading when several options share the page.

With or without a note, retain the original `slots`, their order, editions and optional flags. When an old schema 1 template has no note, 2.5.8 compares the actual slots of peer choices in the same routine and duration. A single choice or a package without a format table supplies no A/B comparison.

Use optional `name` for a printed function and `sectionCodes` for exact labels such as `["T8B"]`. Keep the matching `sectionNumbers`, for example `[8]`. With `selectionMode: "consecutive"`, `["T3A", "T3B"]` requires both recordings in that order from one routine. Mark a slot with `isOptional: true` when the original explicitly allows omission. Use `variantPreference` for a main or replacement preference, and `enforcesVariant` with `requiredDurationMinutes` when the source demands the exact edition. An audio item may declare `classDurationMinutes` after its edition has been verified. Preserve each required slot. If an independently verified source limitation makes a format unplayable, follow the source-limited delivery procedure and retain the playable formats.

When a table numbers positions within its format, its slot may carry one `printedSectionNumber` alongside a different single actual `sectionNumbers` value. The app uses the actual section for selection. QA requires the same printed position and a matching section function already verified against the selected recording and its printed score page.

The agent compares each proposed table and its actual recording choices with the source page. When automatic extraction misreads a table, a `sourceFormatReview` can retain the model's independent physical-page reading and the checked slot bindings. The resulting slots follow the same app schema. A documented `sourceFormatDecisions` entry in the manifest can preserve a genuinely unrepresentable format in its original PDF. See [visual source review](coach-reading.md#处理工具和原件之间的分歧).

Maker evidence such as `sourceTimelineReview`, `sourceFormatReview`, `sourceFormatDecisions`, and `sourceWithoutChapter` retains local source observations and media correspondence for subsequent QA. The App reads the existing cue, chapter, PDF, and class-template fields. The evidence is checked against the package's actual PDF digest, recording packet digest where applicable, and delivered data. A preparation revision must preserve that binding or re-review the affected source. Keep private filesystem paths out of published evidence.
