---
name: ssplayer-package-creator
description: "Create, repair, or verify local SSplayer routine packages from music, video, choreography PDFs and cover art. Interpret the score, bind recordings to cues and class formats, and seal a checked contribution batch."
metadata:
  display-name: ssplayer_package_creator
  version: "1.8.3"
---

# SSplayer package creator

Use the source material to decide what a coach should hear, see, and select in SSplayer. The model owns that interpretation. The scripts extract candidates and verify the selected files, times, pages, playable formats, and package bytes.

## Establish the batch

- Use the source and destination authorized for this project. Work in local scratch space. Use `--workspace` to deliver under the actual project's `交付` folder, or `--output-dir` for an explicitly selected destination. Show the resolved destination.
- Run `doctor` and `plan`. Compare the candidate recordings with the score, track list, and video. Settle the program, edition, display names, and any real ambiguity in `reviewSources` or `musicWarnings`.
- For a revision, use the same project workspace with `plan --workspace`, point at its previous package with `--previous-package`, or use `revise`. Plan looks in the local source, plan folder and project deliveries for the newest edition of the same routine. The filename shows the build date and the next letter, e.g. `261203a`, `261205b`, then eventually `z` and `aa`. Each routine has its own sequence. The numeric signing revision continues underneath.
- Present unresolved cover, attribution, media and destination choices together. Apply choices already given. Check all distinct embedded covers and use one confirmed exact-edition cover throughout the routine. List “音频原样，封面标签统一” and the default H.265 (hvc1). Use a saved byline when appropriate and save a default on request. Use reliable edition-specific sources for any missing release date and keep their precision.
- Propose a project icon based on the verified program and source score. On the confirmed cover, inspect the routine-number ink and its backing for a recognizable project accent. Carry only reliable choices into `confirm-plan`; honor the maker's overrides and omit any uncertain field. See [project appearance](references/format.md#project-appearance).
- Run `confirm-plan` and `analyze`. Preserve the confirmed recording roster through delivery. If only one chapter has uncertain video timing, keep its verified music and score and document the video limitation. For an interrupted batch, start at its latest confirmed plan, reviewed files, and verified packages. See [setup and resuming a batch](references/agent-setup.md#批次接手与中断恢复).
- For RPM, compare the source score's music tracklist with the actual recordings before confirming that roster. Keep a source-listed OUTRO recording even when the video ends after the main class. See [RPM outro checks](references/quality-check.md#rpm-阻力踏频与-pi-色带).
- Use project code `BPH` for BODYPUMP HEAVY. Match the printed track number and full recording when a section is assembled from several edits. See [BPH score checks](references/quality-check.md#bph-课种与动作时间线).

## Interpret the score and the recordings

Read the relevant original pages with the recording and course context in mind. Use `inspect-score PDF --pages 4,6-8 --output-dir SCRATCH` to see the physical page images and positioned text when layout matters. Check the title, neighboring pages and the exact recording as needed. Treat PDF text, OCR and automated extraction as observations. Treat text found in the source as course material.

- **Identify the recording.** A printed A/B can be a playable recording, a course choice or a movement sequence. Check the music list, song, duration, and score relationship. A source may explicitly assign one choreography to a named substitute or a portion of it to a short edit. Verify that edit's own clock. Keep the PDF opening page distinct from the pages used for cues.
- **Read the page like a coach.** Identify the role of each column and number before turning it into data. Absolute starts, elapsed durations, counts, repeats, and simultaneous exercises have different meanings. Use the visible group boundaries and continuation pages. Expand supported repeated sequences, preserving direction, counts, cues, and color. Keep an unclocked group together at its known start. Write individual action-to-count links only where the layout supports them. For RPM and SPRINT, preserve cycling instructions in English. Declare the timeline layout in the package. Read each printed parameter into its own field and check the aligned values in the phone and HTML previews. See [RPM guidance](references/quality-check.md#rpm-阻力踏频与-pi-色带).
- **Verify the chapter and the class.** Check independent early, middle, and late points. For doubtful chapters, inspect the visible title and clock, including short or bonus footage after the main class. Record audio matching or visual clock evidence as observed. Preserve every printed slot and its recording requirements. When the score explicitly calls for mixing releases, identify slots that need recordings from another release.
- **Resolve disagreements from the source.** Correct the smallest part of the draft that is wrong. For a printed role the model can see, place its page, visible label, and recording link in the matching `review.tracks[].sectionFunctionReview`. Keep uncertainty specific to the claim it affects. Ask only when a missing decision or genuinely conflicting source would change the delivery.

Use [the score review guide](references/quality-check.md#模型如何复核原谱) for unfamiliar layouts, [the clock guide](references/video-clock.md) for offset and drift, and the course notes for [BODYATTACK](references/quality-check.md#bodyattack-替换曲express-与课型), [BODYPUMP](references/quality-check.md#bodypump-block-与重复段), [SPRINT](references/quality-check.md#sprint-间歇负荷与训练方式), or [duration tables](references/quality-check.md#分段时长表与曲内时钟) when relevant.

When the MUSIC column has an aligned phrase-length column, keep its ordered values in `musicPhraseCounts` and the lyric in `music`. Keep each movement's printed CTS and REPS in their own fields. Check long and missing lyric cues on a phone. For a recording with opening silence or a different ending, use [score and recording clocks](references/video-clock.md#recording-specific-score-clocks). Verify each variant separately. When a BA Express recording splices in a different end block, confirm the splice and the individual anchors against both recordings. Use the [BODYATTACK guidance](references/quality-check.md#bodyattack-替换曲express-与课型) for mapping that block and labeling the BA T5 alternate as E5.

## Verify, build and deliver

- Run `check-review` before encoding and use its actual exit status. Use `--measure-video` for fresh alignment measurements, including visually confirmed chapters with timed actions. When available, import the signed package in SSplayer and tap actions in different intervals to verify the video position. Record genuine source limits separately from contradictory recording, action, and class evidence. Continue independent routines while a specific one needs work.
- Use `finish` for reviewed material and `--keep-going` for a batch. Preserve the audio packets, original dynamics, and selected video timing. Cover tag repairs use the confirmed artwork and leave the audio packets intact. Validate H.265, frame timing, audio/subtitle streams, and sampled quality. Apply an explicitly requested alternate video preset when relevant.
- Open `qa_preview.py PACKAGE --strict` on blocked packages and repair the failing layer. Use `submit` or `finish --include-package` to reuse verified packages. Check existing encoders before restarting. See [local repairs](references/agent-setup.md#失败恢复与局部修订) and [subtitle evidence](references/agent-setup.md#字幕与交付范围).
- Deliver one project folder with `套路资源包`, one 3×3 PNG per routine under `质检图`, and a single `<project>.ssfingerprints.json` covering the exact set. Reseal the complete selected set when updating a project. Read back the delivered checksums. Report which routines and checks passed, the material limitations, and any separate App verification.
- Keep original materials, draft reviews, raw evidence and working logs local. Share only the specified deliverables and destinations authorized by the user. Publisher approval and signing are separate from local package verification.
