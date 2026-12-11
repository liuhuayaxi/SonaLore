# SonaLore Course & Video Provider Plugin Guide (`AGENTS.md`)

This directory (`sonalore_app/providers/`) contains **self-contained course & video source plugins** for SonaLore.

If a student or developer asks an AI coding assistant to **"adapt SonaLore for my university's lecture replay platform"** or **"add a new video course platform"**, **you only need to create a single folder inside `sonalore_app/providers/<your_provider_id>/`**. You do **not** need to modify `app.py`, the Task Center, the VGA/MinerU pipeline, or the frontend HTML/JS.

---

## 1. One-Folder Plugin Layout

Copy `sonalore_app/providers/template_university/` to `sonalore_app/providers/<your_provider_id>/`:

```text
sonalore_app/providers/<your_provider_id>/
├── __init__.py          # Exports your CourseProvider subclass
├── manifest.json        # Declarative metadata, capabilities, and UI form schema
├── provider.py          # Implements CourseProvider (4 core methods)
└── prompts/             # Optional: school/course-specific LLM prompt markdown files
```

`ProviderRegistry` automatically discovers every subdirectory containing a `manifest.json` (where `"template"` is not `true`) and mounts it into `/course/api/providers` and the SonaLore frontend.

---

## 2. `manifest.json` Specification

```json
{
  "id": "my_university",
  "name": "XX大学云课堂",
  "short_label": "XX云课堂",
  "version": "1.0.0",
  "kind": "catalog",
  "entrypoint": "provider:MyUniversityProvider",
  "capabilities": {
    "auth_type": "credentials",
    "discovery_mode": "course_catalog",
    "import_modes": [
      "audio_asr_plus_vga",
      "video_direct_no_asr",
      "slides_only"
    ],
    "default_import_mode": "audio_asr_plus_vga",
    "supports_pending": false,
    "supports_replay_jump": true,
    "supports_browser_bridge": false
  },
  "auth_fields": [
    { "name": "username", "label": "学号", "type": "text", "required": true },
    { "name": "password", "label": "密码", "type": "password", "required": true }
  ]
}
```

### Two Provider Kinds (`"kind"`)
1. **`"catalog"` (University LMS / Replay System — e.g. `njupt_smartclass`)**:
   - Students log in with their campus account (`authenticate`), browse their semester courses (`list_courses`), and pick recorded lectures (`list_lessons`).
2. **`"url_input"` (Direct Video / Course Platform — e.g. `bilibili`)**:
   - Students paste a video URL, BV ID, or course link (`resolve_query`), optionally configuring a cookie (`auth_type: "optional_cookie"`), and select parts/episodes to import.

---

## 3. Import Modes (Audio ASR vs. Direct Video Extraction)

SonaLore's Layer-1 `video_pipeline.py` supports three import modes out of the box:

| Mode ID | Description | Audio ASR Required? | Best For |
| :--- | :--- | :--- | :--- |
| `video_direct_no_asr` | **Direct Video Extraction**: Extracts deduplicated key slides (`vga_slides.py`) + MinerU slide OCR + optional CC subtitles + FastNote synthesis. | **No** (skips audio download & ASR) | Bilibili courses, PPT screen recordings, or users without ASR API keys |
| `slides_only` | **Slides Only**: Extracts deduplicated PPT/board keyframes from the video stream and builds a clean slide PDF (`slides.pdf`) + MinerU markdown. | **No** | Quickly turning a lecture video into a printable PDF handout |
| `audio_asr_plus_vga` | **Full Multimodal**: Runs teacher audio ASR transcription + speaker diarization alongside VGA slide extraction, emphasis detection, and MinerU OCR. | **Yes** | Dual-stream university classroom recordings (Teacher audio + VGA screen) |

Your plugin does **not** implement slide extraction, OCR, or note generation—just return `MediaTrackSpec` items in `resolve_media()` and SonaLore's pipeline handles the rest.

---

## 4. Implementing `CourseProvider` (`provider.py`)

Subclass `CourseProvider` from `sonalore_app.providers.base` and implement:

1. **Authentication (`authenticate`, `get_auth_status`, `ensure_session`, `forget_account`)**:
   - Store session cookies or credentials inside `self.state_dir` using `private_json(self.state_dir / "credentials.json", data)` (never hardcode paths outside `self.state_dir`, and **never print passwords, tokens, or cookies to logs/stdout**).
2. **Discovery**:
   - For `"kind": "catalog"`: implement `list_courses(term=None) -> list[CourseCatalogItem]` and `list_lessons(course_key) -> list[LessonGroupItem]`.
   - For `"kind": "url_input"`: implement `resolve_query(query, *, category="") -> list[LessonGroupItem]`.
3. **Media Resolution (`resolve_media(lesson, *, mode="") -> LessonMediaManifest`)**:
   - Return `video_segments=[MediaTrackSpec(url=..., video_id=..., segment_id=..., duration=..., headers=..., kind="vga")]` for slide/screen streams.
   - If `mode not in ("video_direct_no_asr", "slides_only")`, also populate `audio_segments=[MediaTrackSpec(..., kind="audio")]`.
   - If the platform provides CC or AI subtitles (like Bilibili), return `subtitles=[{"start": 0.0, "end": 2.5, "raw": "..."}]` and SonaLore will automatically align slides with those subtitles and feed them into FastNote!
4. **Replay Timestamp Jump (`build_replay_target(record_sources, selected_segment=None, relative_sec=0.0)`)**:
   - Return `{"url": "https://...", "label": "...", "provider_id": self.provider_id, "seconds": relative_sec}` so clicking any timestamp in SonaLore notes jumps straight to that second in the original player.

---

## 5. Verification Checklist for AI Assistants

After creating `sonalore_app/providers/<your_provider_id>/`:
1. Verify discovery:
   ```bash
   .venv/bin/python -c "from sonalore_app.providers import list_providers; print([p.provider_id for p in list_providers()])"
   ```
2. Add a unit test under `tests/test_<your_provider_id>_provider.py` using mocked HTTP responses (`httpx.MockTransport`) and `IsolatedWorkspaceCase`.
3. Run tests:
   ```bash
   .venv/bin/python -m unittest discover -s tests
   ```
