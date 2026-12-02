# OShorts development instructions

## Select skills at the start of each task

1. Identify the requested outcome, the code it affects, and the platform or format of the deliverable. Select skills by that combination.
2. Apply any skill the user explicitly requests. Otherwise, use the most specific match below. Add a second skill only when it covers a distinct part of the work. A routine bug fix, test, build change, or documentation edit can proceed with zero skills.
3. Announce the selected skill the first time you apply it, then read its linked `SKILL.md` before using its workflow. Read referenced files or run skill utilities only as needed for the current task. Resolve their paths from the installed skill directory and use PowerShell and the project Python when applicable.
4. Reevaluate the selection if the task changes. If a local skill is missing, look for the same skill in the active skill catalog. If no copy is available, use the repository and platform guidance when the task can proceed without it.

| Task | Skill |
| --- | --- |
| Review or improve desktop interaction, accessibility, layout, or usability | [ui-ux-pro-max](.agents/skills/ui-ux-pro-max/SKILL.md). Use targeted UX guidance that applies to Qt Widgets. |
| Establish a new visual direction or substantially redesign an existing interface | [frontend-design](.agents/skills/frontend-design/SKILL.md). Implement desktop changes in the existing PySide6 UI. |
| Establish shared design tokens or component specifications | [design-system](.agents/skills/design-system/SKILL.md). Apply the concept through the target stack, such as Qt stylesheets. |
| Style a web deliverable using Tailwind, shadcn/ui, or canvas | [ui-styling](.agents/skills/ui-styling/SKILL.md). |
| Profile Python latency, CPU, memory, I/O, or pipeline orchestration | [python-performance-optimization](.agents/skills/python-performance-optimization/SKILL.md). |
| Improve agent context selection, retrieval, or token use | [context-optimization](.agents/skills/context-optimization/SKILL.md). |
| Create or audit brand voice, identity guidelines, or brand consistency | [brand](.agents/skills/brand/SKILL.md). |
| Produce a logo, icon set, corporate identity package, or social imagery | [design](.agents/skills/design/SKILL.md). Use the dedicated skill for a standalone banner, deck, or token system. |
| Produce a banner for promotion, social media, web, or print | [banner-design](.agents/skills/banner-design/SKILL.md). |
| Produce an HTML presentation | [slides](.agents/skills/slides/SKILL.md). |

For work focused on FFmpeg, encoders, or GPU compatibility, inspect the bundled binaries and native Windows runtime and consult the relevant primary documentation. Use the Python performance skill when the task also covers Python profiling or orchestration.

## Preserve the Windows application

- Develop and validate in native Windows PowerShell or cmd with the existing PySide6 app, project-local Python, and media tools. Keep the source launchers and PyInstaller OneDir workflow working. WSL and Docker are outside the supported workflow.
- Make incremental changes. Preserve existing user workflows, CPU fallbacks, clip and caption behavior, exported data, settings, SQLite compatibility, Windows Credential Manager integration, and owned-process cleanup unless the task explicitly changes a behavior.
- For optimization work, present a prioritized plan before editing application source. Use comparable inputs, record cold and warm state, and measure the affected stages. For hardware work, distinguish advertised support from a successful runtime test and check the CPU path.

## Verify in proportion to the change

- Follow explicit task-specific testing instructions. Reuse completed verification when the affected implementation has not changed and the evidence still applies.
- For small UI or typography fixes, do minimal targeted verification and one representative native visual comparison. Run broader regression or media smoke checks only when the change affects those paths.
- For new features or significant backend changes, run appropriate unit and regression tests, verify the affected workflow, and run smoke tests where relevant.
- On Windows, use `.\.venv\Scripts\python.exe -m pytest` for the selected unit tests and `.\.venv\Scripts\python.exe -m tests.integration_smoke` when media smoke testing is relevant. Check the relevant native entry point for startup, shutdown, or dependency changes that affect it.

## Native application identity

- Use **AutoClip Studio** and the official icon in the bundle, launchers, splash, and Qt windows. Keep the macOS bundle ID `com.autoclip.studio` and Windows AppUserModelID `AutoClip.Studio` stable. Set the Windows ID before creating windows and use it on installer shortcuts.
- The macOS app bundle owns the foreground GUI. Its Apple Silicon executable loads CPython from the project virtual environment on the AppKit main thread. Keep the primary activation policy regular and preserve Finder and Dock reopen. Windows uses the windowless source runtime with the existing launcher Job Object and the OneDir windowed entry point.
- Acquire the desktop session gate before creating a splash or running setup. The managed GUI adopts the launcher’s ownership. A redundant launch requests activation of the existing session, including when it is busy or minimized. The OS releases ownership after exit or process death.
- Keep setup validation and media workers separate and owned. Preserve cancellation and settings flush on exit. Keep source edits usable without rebuilding the launcher. When changing startup or identity, exercise the native bundle or executable, activation, shutdown, and splash on the available platforms and document the verification gaps.
- Keep hardware monitoring lifecycle-aware: cache static hardware capabilities off the UI thread, avoid continuous UI telemetry timers or periodic hardware subprocess polling during idle operation, and scope live thermal/memory checks strictly to active processing sessions.

## Native Typography Policy

- Prioritize crisp, smooth, readable native UI typography with consistent font weights, spacing, and high-DPI behavior.
- Prefer direct native Qt widget rendering. Avoid unnecessary offscreen rasterization and conflicting rendering overrides.
- Choose font assets, hinting strategies, and supported font backends based on verified visual quality. Use platform-specific implementations where beneficial and preserve the currently approved macOS typography.
- Preserve system-wide font smoothing settings.
- Verify appearance in a representative native comparison, including fractional display scaling where relevant. Automated tests alone cannot establish visual acceptance.
- Windows typography is **OPEN — Owner visual acceptance pending.** See [the current experimental baseline](HANDOFF.md#windows-typography) for status.

## Windows graphics initialization

- Honor native display scaling through the Qt backing store. Refresh device-dependent image caches on `DevicePixelRatioChange`. The source launcher splash opts into per-monitor v2 on its own WinForms thread and draws its existing logical layout at the window's DPI. Keep application-wide scale and preview graphics backend overrides out of production startup.
- Keep QWidget text CPU-rasterized and let Windows manage the GPU for the Qt Multimedia preview by default. Verify adapter selection against the process that owns the preview graphics context. A source launch goes through the virtual-environment redirector to the checkout's managed `pythonw.exe`; a OneDir launch hosts the GUI in the packaged executable. Use Windows Graphics settings for an owner-selected per-app override. Keep CUDA, NVENC, and CPU fallback independent of desktop graphics preference.

## UI/UX design guidelines

- Simple by default, powerful when needed.
- Use consistent Lucide iconography (`autoclip_studio/ui/icons.py`) with neutral tones for inactive controls and red accent for active/selected controls.
- Prefer progressive disclosure over exposing technical complexity upfront.
- Provide contextual, plain-English explanations for technical controls.
- Use subtle, consistent micro-interactions (`autoclip_studio/ui/motion.py`) and never sacrifice responsiveness for decorative animations.
- Reuse existing components, delegates (`RichComboDelegate`), and design tokens (`theme.py`).
- All dropdowns must reuse the shared opaque dropdown design system (`autoclip_studio/ui/dropdown.py`), keeping popup surfaces and viewports fully opaque with theme-aware tokens, native interaction behavior, and optional contextual descriptions only where helpful; never sacrifice readability or stability for animations.
- Maintain a single source of truth for configuration (`SettingsStore`).
- Use semantic typography roles from `theme.py` and reserve monospace for logs and telemetry. Check text and icons at fractional display scaling when affected.
- Use semantic theme tokens and the shared logical-pixel spacing scale. Align related controls, give content room to wrap, and use a single container per meaningful group.
- Use purposeful empty states with concise next steps and local artwork or Lucide icons. Preview actual media when available and identify illustrative previews.
- Check narrow and wide layouts and Light and Dark themes when the change affects them. Preserve approved page structures, native input and keyboard behavior, and stable scrolling. Prefer visual stability and responsiveness when motion competes with either.

## Manage context

- Read active instructions and source files relevant to the task. Use targeted searches and Git diffs to narrow what you load.
- Consult historical documents selectively and skip unrelated feature history. Reopen completed investigations only when new evidence warrants it.
- Keep [HANDOFF.md](HANDOFF.md) concise and archive obsolete implementation reports. Distinguish verified facts, assumptions, and unresolved issues.
- Treat temporary experimental configurations as baselines for evaluation. Adopt permanent rules only when the underlying decision is established.

## Commit completed changes

- After validating each task that changes repository files, create a local Git commit for the task before reporting completion. Stage only the task's changes unless the user asks to include other work. Include the commit hash in the handoff. Push only when the user requests it.
