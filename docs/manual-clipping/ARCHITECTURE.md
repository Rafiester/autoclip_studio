# Architecture

## Integration

The native launcher enters main.py and gui.run, which creates MainWindow. Project remains one route in FloatingSidebar. MainWindow.project_tabs is a native QTabBar that selects one of two widgets in project_workflows. The original Link/Local stack, source preview, form, and action footer live in the default AI Auto Clipping page. The Manual page creates its workspace on first use and keeps it mounted.

## Manual Clipping modules

| File | Responsibility |
| --- | --- |
| autoclip_studio/manual_project.py | Qt-independent source, range and settings records. SelectionState validates and owns committed edits. |
| autoclip_studio/ui/manual_clipping/workspace.py | Selection layout, source controls, action availability, settings-step navigation, and scoped shortcuts. |
| autoclip_studio/ui/manual_clipping/preview.py | ManualPreview attaches a lazy QMediaPlayer and QAudioOutput to an aspect-preserving QVideoWidget. It emits source, position, and availability signals. |
| autoclip_studio/ui/manual_clipping/timeline.py | ManualTimeline and TimelineCanvas draw source time and ranges, handle pointer selection and publish seek or selection intents. |
| autoclip_studio/ui/manual_clipping/clips.py | SelectedClips displays output order, active selection and accessible range operations. |
| autoclip_studio/ui/manual_clipping/editing.py | EditingSetup binds controls to EditingSettings and presents output order and duration. |

The preview uses the existing Qt Multimedia platform policy, local video drop zone, and Generated Clips fullscreen window. Other reused components include SectionCard, VectorLabel, VectorItemDelegate, EmptyState, FlowLayout, Lucide icons, and the shared opaque dropdown. The canvas uses existing theme tokens and the approved platform text helper. Hiding Manual or entering Editing Setup pauses playback. Closing MainWindow releases the source and fullscreen video output.

## Existing processing boundaries

SettingsStore owns global settings and uses the operating-system credential store. Database and PipelineWorker own saved jobs, and Pipeline calls the app's downloader, transcription adapters, provider clients and renderer. Queue and Generated Clips display their results. DependencyManagerView inspects the dependency manifest and toolchain. ProcessManager and find_media_tool locate FFmpeg and FFprobe, while rendering.py selects native encoders or CPU.

Manual Project state is session-local and owns no job, DB row, persisted settings or provider. Qt reports local video metadata and duration directly. No new subprocesses or recurring timers are started by Manual Clipping. Future rendering and job integration belongs at the project-to-processing boundary after a Manual Project can supply an independently validated selection.
