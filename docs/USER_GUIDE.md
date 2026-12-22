# Universal Converter

## First conversion

1. Open **Universal Converter.exe**. A single-file build unpacks once under `%LOCALAPPDATA%\UniversalConverter\Apps`. For a portable ZIP, extract the entire folder and keep all the subfolders beside the launcher. If you have the source code, follow the [setup instructions](../README.md#run-from-source).
2. Drop a local file or folder onto **Convert**. You can also select **Add files** or **Add folder**. The app reads the contents and looks for compatible operations.
3. Select a row. Check the detected type and preview, then open the output picker. Search by extension or task. The same extension can mean different things. For example, a searchable PDF uses OCR, while an Office PDF uses the document's layout.
4. Read the note under the destination. Use **Conversion settings** for quality, pages, language, streams or other options. Some operations need no configuration.
5. Choose a destination at the bottom or leave the default. A new **Converted** folder goes beside each source. The side panel can set a separate location and name for one row. Enter a name without the extension.
6. Click **Convert**. When it finishes, inspect warnings, file details and the result. Use **Folder** to locate the export. Existing files keep their names and contents. A name collision adds a number to the new file.

Choose a local, writable folder with room for temporary data as well as the result. Keep originals until you have checked important files. Successful validation checks the output structure and selected properties. A human review is important for recognition, complex documents and color-sensitive media.

## Batches and presets

- Use **Ctrl** or **Shift** to select several rows. **Set output** lists operations common to the selected files. Different rows in the same batch can have different targets.
- **Convert** starts all ready rows. The queue menu can start just the selection, change priority or remove entries. Removing a row leaves the files on disk.
- **Combine** makes one result from compatible inputs in queue order. Use the queue menu to change order first. Supported groups include PDFs, pictures, audio and video. Combine an audio recording with pictures to make a slideshow.
- To reuse settings, open **Conversion settings**, adjust the options and save a named preset. The preset is specific to an operation. Review source-specific tracks, ranges, encoding and private text fields on each file.
- The pause button holds new work while active conversions finish. Stop a job to cancel it. An error in one file leaves the other jobs running.
- **History** can reopen a result, show its folder or add a past conversion to the queue. Check the file before retrying an interrupted job. A retry starts from the beginning.

Folder import includes subfolders by default. Turn it off in **Preferences** to import one level. Keep the destination outside repeatedly imported trees if you want to avoid importing old exports.

## Documents, books and PDFs

**Office** uses LibreOffice when available. Choose this for Word, PowerPoint or spreadsheet layouts, including older compatible formats. Font substitution and different layout rules can change pagination. Compare the output with the original, especially formulas, links and page breaks. The app blocks known macro-bearing inputs from native export.

**Document**, **Markup** and **Ebook** reflow content. Use these for headings, text and structure. Page positioning, interactive content, linked assets and styling may change. Choose an input encoding if the preview shows incorrect characters. Save multilingual text as UTF-8 when possible.

A text-based PDF can export editable text to Word. Reading order and complex tables may change. If you cannot select the original text, use **OCR**. To keep a PDF's visible pages, use page operations or render to images. Page ranges use one-based numbers. For example, `3,1,5-8` starts with page three, then page one, then pages five through eight.

**Original page appearance** in Word and **Page images** in PowerPoint use one picture per PDF page. Text in the picture is not editable. PowerPoint uses one slide size, so mixed page sizes can have margins. Only enable speaker notes if you want to include each page's text layer. It can contain invisible or inaccurate text. For pictures of a spreadsheet, presentation or word processor file choose **Office layout** and a range of printed pages.

An ebook must be accessible without DRM. The app does not remove protection. Email and document attachment exports can carry unsafe files. Inspect them before opening anything.

PalmDOC, TCR and supported older MOBI editions can supply text for reading, narration or conversion. The MOBI reader uses the older text layer only. Newer Kindle editions and HUFF/CDIC compression are unsupported. For **PalmDOC text** or **Psion compressed text**, choose the book character set that your reader expects. These formats store plain text without a dependable encoding tag. Reopen with a specific encoding if accented letters look wrong.

For **HWPX**, choose the sections you want in reading order. For example, enter `2,1` to put the second section first. Export DOCX or HTML for editable tables. Text and narration flatten the rows. Equations appear in their original notation. Use **Extract attachments or media** for embedded images. Page layout, headers, footers and drawing objects are omitted.

For **XPS and OpenXPS**, choose **PDF · fixed pages** for the original page dimensions, curves and lettering. Letters become outlines. Choose **Plain text** or **PDF · reflow** for stored Unicode text. This may include hidden runs or read across columns. Choose **OCR** for a visible, searchable copy when the document uses scans or lacks Unicode. Select one page for a picture, or several pages for a ZIP. Unsupported brushes, font features or geometry can prevent rendering.

## OCR and screen text

Choose **Recognize text** for a scan or use **OCR** in the output picker. Select the correct language or a language pair. Start with automatic layout. Use a single block for a tightly cropped page, or sparse labels for scattered words. Try contrast enhancement, deskew or orientation detection when available.

- **Scan cleanup** can smooth grain automatically, use a black-and-white copy or compensate for uneven paper brightness. Try **Off** on tiny text. **Straighten tilted lines** handles small tilts in horizontal text and expands the image to keep corners.
- **Searchable PDF** places recognized text over a rendered page. Noise filtering affects recognition only. Orientation and straightening change the visible background too. Existing vectors, annotations, signatures and links can be flattened. Keep the original.
- **JSON** includes recognized words, boxes and confidence. A high score can still contain a wrong number or spelling.
- **Word** or **Plain text** gives editable content. **Reconstruct table** estimates columns from word positions. For a PDF with selectable ruled tables, try the table extraction operation before OCR.
- **Screen text** samples video at a chosen interval. A crop uses width, height, left and top in pixels, such as `800:300:40:20`. Use a shorter interval to catch brief changes. A long selection can need a larger interval to stay within 10,000 samples.

Printed text works best. Handwriting, formulas, diagrams, complex reading order and blurred or tiny labels are especially unreliable.

## Transcribe and translate

Select **Transcribe speech** or choose a **Transcribe** output on a recording with audio. Choose **Editable transcript** for the richest file. It stores text, timing and available word probabilities in JSON. SRT and VTT work with many players. Word, PDF, Markdown and text are useful for reading.

- Check the **audio track**. Multiple language tracks can contain entirely different speech.
- Use automatic language detection or set the spoken language. **Translate to English** changes the language of the output. Select the original language mode to keep the spoken language.
- Whisper Base is a multilingual local model. Larger models use more memory and can take longer. **CPU** uses quantized inference. Automatic selection can retry on CPU if NVIDIA inference fails.
- **Possible missed speech** looks for sustained voice in gaps of two seconds or more between words or segments. **Flag for review** leaves the first reading unchanged. **Retry gaps and include new speech** runs recognition again on eligible gaps between cues, without the preceding text or silence filter. It can add incorrect words. Choose editable JSON to identify those additions. Other formats include the accepted words without these markers. **Skip the extra check** avoids the second voice scan.
- A context prompt and vocabulary can help with names and technical terms. Recognition can still introduce mistakes or omit words. The silence filter may skip quiet speech. Compare difficult passages with the recording.
- **Keep recognition segments** retains the engine's phrasing. **Group into reading paragraphs** combines nearby phrases by speaker. **Timed subtitle lines** uses word boundaries and up to two lines per cue. Long words or incomplete word timing can exceed the targets.
- **Estimate speaker labels** clusters voices. Labels are anonymous and can change between files. Try the expected speaker count or word-level speaker changes for interviews. Clustering accepts up to two hours at a time. With one microphone per channel, choose channel labels instead.

Recognition is an estimate. The app does not generate summaries or identify people. Check names, numbers, omissions, silence and overlapping speech.

## Lecture timelines

Use the **Lecture** group for recordings that include audio and slides or captions. Choose the spoken language separately from the on-screen language. Set the sample interval and crop, select a subtitle stream when available, and choose whether trimmed times refer to the original recording.

- **HTML** makes a self-contained reading view. Speech links to the matching screen entry when available. Optional reduced images show the sampled region. The export can include up to 120 previews or 12 MiB of JPEG content. Review them for private material before sharing.
- **JSON** keeps speech, screen text and embedded captions on separate editable tracks. This file stores timing and text without the original audio or slide images.
- **Word** and **PDF** put the labeled entries in time order.

Adjacent identical screen readings are grouped. A sample is evidence of what was visible at that moment. It cannot establish exactly when a slide changed. Caption language and translation may differ from the spoken track.

## Review a transcript

Open **Transcripts** and select a compatible subtitle or JSON file, or click **Edit transcript** on a completed conversion. Search by text or speaker. Double-click a cell to edit it. A time can be entered in seconds or as `00:03:14.250`. Keep start times in chronological order and set the end after the start.

Select a row and click **Play cue** to hear up to 30 seconds on Windows. When opened directly from the queue, a recording can be linked for the current session. Otherwise choose the original recording. The actions menu can change or disconnect the recording, display word timing or rename a speaker throughout the selected track.

Click **Review** or press F4 for the next flagged cue. Shift+F4 goes back. Warnings cover scores below 60% on a cue or word, estimated caption stops, unreadable pictures, possible missed speech and second-pass additions. The count follows your search and selected track. Double-click a score to inspect individual word times. Search only changes which rows you see. Exports keep the whole track. Scores are estimates, and a high score can still hide an error.

**Play gap** listens to up to 30 seconds of possible missed speech near the current cue, using the flagged channel where available. Compare with the recording before adding or amending a cue. Check every listed interval before choosing **Mark gaps at this cue as reviewed** in the actions menu. This removes the reminders from the editable copy. Short omissions, quiet voices and speech within a continuous cue can escape detection. Music and noise can cause false warnings.

The **Score** column shows an estimated recognition confidence when available. Changing text or timing drops the old word information for that cue. Renaming a speaker retains the timing. For a lecture, switch between the available tracks above the table.

**Export** always writes a new file. Use JSON to save editable work across sessions. The HTML timeline also displays all tracks. Other destinations export the selected track only. Opening a new transcript or closing the app can discard edits that have not been saved to JSON.

### Picture subtitles

Add a Blu-ray SUP file or one member of a VobSub pair. Keep the .idx and .sub beside each other with matching names. The desktop groups the pair when dropped together. For a video with compatible picture tracks, select **Subtitles** and choose **Picture track** in settings. The preview for a standalone file shows the first track.

- **Subtitle pictures** saves transparent PNG images and a timing.json index with times in seconds and placement in pixels. This works without OCR.
- **Picture OCR** reads each display at the track's timestamps. Choose the text language. Start with **Light letters** for white or yellow text, use **Dark letters** for dark text and try **Use opacity only** if there is no outline. Use **Editable transcript** to keep confidence scores. Select **Edit transcript** after conversion to review names and low-confidence readings.
- Empty readings appear as [unreadable caption] so the timing stays visible. If every reading is empty, change the color setting or save the pictures. A missing final stop can add an estimated three seconds. Watch for a warning.

For captions burned into the video image, use **Screen text** instead. This samples frames and cannot recover exact caption boundaries.

### Broadcast captions

Choose **EBU STL** for binary subtitle exchange. Select 25 or 30 fps and a character table that covers the entire programme. On import the default clock starts at the recorded programme origin. Select **Original clock** to keep absolute times. Styling, comments and placement are omitted.

For **Scenarist SCC** choose CC1 or CC2 in the conversion settings. The transcript editor opens CC1 directly. To edit CC2, first convert that channel to JSON. Leave parity checking enabled unless you need to recover a damaged file. Check the final time if the last caption never clears. Roll-up and painted captions become plain timed lines.

SCC export writes CC1 at 29.97 fps. Drop-frame skips timecode labels so the clock stays close to elapsed time. Non-drop numbers every frame consecutively. Keep each row within 32 characters, check accented characters, and leave loading time before each new caption. Overlaps, one-frame gaps and unsupported characters fail with an explanation. Use **Timing shift** for an existing subtitle or **Programme offset** for transcription only if the video has corresponding lead-in. For a programme that begins speaking immediately, keep WebVTT or edit the timing in JSON first. Check either broadcast format on the target equipment before delivery.

## Narration and slides

Select **Read aloud** or a **Narrate** target on text, supported documents, ebooks or timed text. Choose a voice that matches the language, then set the speed and paragraph pause. Windows voices depend on your installation. Kokoro provides additional local voices when its pack is present.

Pronunciation rules replace whole terms in spoken text. For example, `NASA=nah suh | SQL=sequel` changes how these terms sound. Check uncommon words and numbers. The original slide wording stays intact.

Choose **M4B** to make an audiobook. It can set a title and author and add chapter markers at recognized chapter labels, paragraph boundaries or roughly ten-minute intervals. Provide a label such as **Chapter 1** on its own line for best results. The MP4 option generates timed text slides. Choose a dark or light background and enable optional selectable captions if available. Available fonts affect glyph coverage.

Long narration uses a temporary WAV. A single narration must fit the WAV size limit. Split a very long book by chapter when necessary.

## Audio and video

Choose a **container** such as MP4 or MKV and compatible **codecs** for the streams inside it. A player may support the container and still lack the selected codec. For broad compatibility, try MP4 with H.264 and AAC.

**Remux** copies compressed streams into a compatible container. It avoids another compression pass. Cuts can depend on the source keyframes. Choose regular video conversion to resize or apply filters. When available, **Copy compatible audio unchanged** keeps the audio packets while re-encoding video. Audio effects require an encoder.

Under **Integrity**, choose **Decode the entire output to check for errors** for important recordings. The normal check decodes all audio and video up to two minutes and samples the first three seconds for longer or unknown durations. A full check reads through the end before publishing the file. It takes longer and cannot prove that every source detail was preserved.

If a damaged recording fails to decode, use an intact source when possible. **Attempt recovery from damaged media** allows the decoder to skip errors on supported operations. Audio or frames can be missing and timing may change. Recovery can still fail. It keeps the original file and does not relax the output checks.

- Check the selected audio or subtitle stream. Choose **No audio** for a silent video. Fonts and subtitle layout may change. Bitmap captions cannot generally be converted to editable subtitles without recognition.
- Start and length are in seconds. A length of zero uses the remaining duration.
- Set one dimension to keep proportions. With both dimensions set, choose fit with padding, fill with cropping or stretch. Check the crop against the original frame size.
- Tracker modules such as MOD, XM, IT and S3M are scores with samples. Audio export plays the score through the installed tracker reader. With OpenMPT, **Song number** 0 plays every song. Enter 1 for the first song, 2 for the second and so on. Trimming applies within that selection.
- Automatic pixel format is a good starting point. Some codecs cannot store 10-bit video or a particular chroma layout. HDR tone mapping requires suitable source color tags and filters. Check brightness on the intended display. Re-encoding can change mastering metadata.
- Hardware encoding choices appear after short trial encodes. The selected device can override the software codec. Drivers and input details can still cause a fallback. CPU encoding and CPU decoding are separate choices.
- Set a loudness target to normalize the final channel layout. Two-pass processing measures the recording first. Silence and very short signals may be impossible to measure. For an unchanged recording, leave loudness and denoising off.

For headerless audio or video, use the raw media import option. Supply the exact format and rate plus channels or frame dimensions. A matching file size does not prove the layout is correct.

## Images, data and archives

For images, check alpha support, animation and page count before choosing a destination. JPEG loses transparency and uses lossy compression. Choose a frame-preserving route where available for animations. A ZIP of frames or rendered pages keeps the sequence together. A camera RAW conversion develops the image and may change colors.

**Preview output** inside image settings creates and verifies a temporary copy. Compare it with the original side by side or use the view selector to inspect either image. The file size and dimensions come from that copy. The window scales images for display. For sequences it shows the first selected frame and first output frame. Return to settings to make adjustments. The preview does not write to the destination or add a history entry.

**Camera originals** have a **Develop RAW** section. Choose **TIFF · 16-bit RAW development** or the equivalent PNG option to keep more tonal detail. The default uses the camera white balance and adjusts brightness. Choose **Display · fixed brightness** to compare exposures, or **Linear RGB** for workflows that expect linear channel values. Linear images can appear dark in everyday viewers. Highlight reconstruction estimates color where values have clipped. The output has no embedded ICC profile. Save the original sensor data separately.

**High precision images** work best on direct routes. For JPEG XL, a distance of 0 uses lossless encoding of the supplied pixels. OpenEXR offers 32-bit float and 16-bit half. PFM and Radiance HDR discard alpha. Use 32-bit EXR or lossless JPEG XL to keep floating-point highlights and negative samples. Color profiles, layers, hidden colors in transparent pixels and scientific metadata can be lost. RGBE is lossy.

When converting a floating-point image to a display image, **Exposure** changes brightness by powers of two. Use −1 stop to halve the values. **Keep sample values** keeps the existing curve. Choose **Linear to sRGB** for a linear source intended for a standard display. These exports clip outside the 0–1 range after exposure. Preview, OCR and page assembly use a standard 8-bit rendering. Export a corrected PNG first for a different appearance in those workflows.

For spreadsheets, choose an Office or workbook route when formulas and sheet structure matter. A row-oriented table export usually reads values from one worksheet. Missing cached formula results can appear blank. Text exports can lose number formats and leading zeros. Use JSON Lines or Parquet when processing many records. Keep a copy of the source and check identifiers, dates, totals and null values.

**DIF** and **SYLK** exchange stored values. Choose the character set the other program expects. For the tested LibreOffice build on Windows use Windows-1252 for DIF and UTF-8 for SYLK. Prefer XLSX if a recipient cannot read your language in a legacy file. Missing DIF cells become empty strings. SYLK exports logical values as 1 and 0 by default because some readers turn both TRUE and FALSE into zero. Formula results may be out of date. A formula without a saved SYLK result cannot be imported.

For PDF and Outlook MSG files with embedded files, choose **Extract attachments or media** to get a ZIP. The same command reads EML, MBOX and media folders in supported document packages. The app never follows attachment links. For email and PDF files it adds a **.data** suffix. Check the source before renaming or opening any item. **Attachment inventory · SHA-256** writes a JSON list of original names, safe ZIP names, sizes and checksums. The names can contain private information.

CBR and CBZ books can become a PDF or multipage TIFF. Page numbers follow filenames in natural order, so page 2 comes before page 10. For CBR, choose **Comic book · ZIP with PNG pages** to save selected pictures as a CBZ. This omits non-image items. Choose a standard ZIP archive instead to keep all ordinary files.

Archive conversion repacks supported regular files. Dangerous paths, links, encrypted entries and excessive expansion can be rejected. Empty folders, file permissions and original compression settings may change. Conversion does not scan contents for malware. The optional archive reader adds common RAR, CAB, LHA, AR, CPIO, ISO 9660 and XAR inputs. Some compression methods, split sets and protected archives require another tool. **File inventory and SHA-256** lists names, sizes and the hashes of the bytes read.

## Engines and privacy

**Engines & models** lists detected tools and available model packs. Use **Refresh engines** after adding a trusted local component. **Diagnostics** can include local paths. Review them before sharing.

Conversion runs locally. No account or cloud processing is required. **Download** requests public files from the named host and follows approved delivery redirects. It verifies pinned checksums. Cancelling discards staged files. **Remove** acts only on app-managed copies. Bundled models and shared cache entries remain in place.

**Preferences** controls previews, recursive import, theme, default location and local history. With history on, the app saves input and output paths, job settings, status and diagnostics in a local database. Prompts, vocabulary and pronunciation substitutions are excluded from saved job settings. **Clear history** removes inactive records without deleting exports. Turning history off affects future jobs. Settings and saved presets are separate.

Use **Data folder** to locate per-user data. The default location is `%LOCALAPPDATA%\UniversalConverter`. Treat the folder, outputs and temporary files as private. Worker processes limit resource usage and isolate crashes. They still run with your Windows account's permissions. Use an isolated environment for untrusted material.

## Troubleshooting

Start with one or two parallel conversions. The memory limit applies per Windows job. Leave headroom for Windows and the desktop app. Some native engines manage their own threads. Prefer one large job at a time for high-resolution media or large speech models. Reduce the page range, resolution or duration before raising the memory limit.

- **Missing engine or codec**. Check **Engines & models**, refresh and choose a compatible target. Keep all application folders together.
- **Wrong type or failed detection**. Check that the file is complete. Renaming an extension does not convert contents. For raw media specify the layout explicitly.
- **No text or speech**. Check the selected language, page range, track and audio. Try OCR on scans, or turn off the speech filter on a quiet recording.
- **Access denied or disk full**. Close the file in other programs, choose a short local destination and check temporary space. Avoid network paths.
- **Encrypted or protected input**. Supply a copy that you are authorized to access in an unprotected form. The converter does not unlock protected files.
- **Unexpected shutdown**. Inspect the destination and use **History** to add interrupted work back to the queue. Review settings again before starting.
- **Session-only history**. If the local database is unavailable, the app keeps new settings and history in memory until you close it. Your conversions still go to the selected folders. Check free space and permissions, then restart. Back up the data folder before attempting database repairs.
- **Launch failure**. Ensure the archive was fully extracted. From the extracted folder, run `.\uconvert.exe --version` and `.\uconvert.exe engines` in PowerShell. Keep private paths out of public logs.

## Keyboard and maintenance

- **F1** opens this guide. **Ctrl+F** focuses the search field. Press **Enter** to browse matching topics and **Escape** to return to the application.
- **Ctrl+1 to Ctrl+5** switches between Convert, Transcripts, History, Engines & models and Preferences.
- On Convert, **Ctrl+O** adds files, **Ctrl+Shift+O** adds a folder, **Ctrl+E** opens settings for the selected item, and **Ctrl+Enter** starts ready jobs.
- Use **Tab** to move between controls and **Enter** to activate a focused action.

To update, close the app and extract a trusted newer build to a fresh directory. Keep the old folder until you check the new one. There is no background updater.

To uninstall, close Universal Converter and keep any exports you need. For a portable ZIP, remove the extracted folder. For a single-file build, remove the EXE and its version folder under `%LOCALAPPDATA%\UniversalConverter\Apps`. To remove settings, managed downloads and history too, first locate the data folder in **Preferences** and remove only that application's data after closing the app. Independently installed engines and shared model caches are separate.
