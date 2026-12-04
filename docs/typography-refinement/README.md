# Lightweight typography refinement

The shared hierarchy in autoclip_studio/ui/theme.py previously used Regular body and helper text, Medium navigation and buttons, and frequent SemiBold headings, badges and selected controls. The current hierarchy uses Light for body and helper text, Regular for ordinary controls and dense information, Medium for active navigation, active tabs, buttons and section headings, and SemiBold for page titles. Bold remains available for the existing splash branding. Monospace faces remain separate. On-video typography retains its own settings.

The genuine Poppins Light TTF is registered through the existing QFontDatabase loader. The bundled SIL Open Font License applies to all five faces. The Light file has SHA-256 650ba57fa99d12ec40c31ccfb680be656be4497fbe14164617d67e32ffe9cd46. [Official Poppins Light asset](https://github.com/google/fonts/blob/main/ofl/poppins/Poppins-Light.ttf)

Local font weights were aligned in the Project, sidebar, Settings, dropdown, Queue, Clips, speech, storage, performance and splash widgets. Manual Clipping and its review panels inherit the shared roles. The font rendering and subtitle paths have no changes.

## Windows desktop comparisons at 125%

- Dark, 1440 × 820 logical pixels. [Before](before-dark-project.png) · [After](after-dark-project.png)
- Light, 900 × 700 logical pixels. [Before](before-light-manual.png) · [After](after-light-manual.png)

QFontInfo resolved Light 300, Regular 400, Medium 500 and SemiBold 600 to their named Poppins faces in the updated native application. The baseline resolved a Light request to the Regular style.

## Verification

- Native Windows source GUI captured both themes, switched Project workflows and visited Queue, Clips and Settings before shutdown.
- Seven tests passed in tests/test_theme_system.py and tests/test_manual_clipping.py.
- Seven tests passed in the font resolution test in tests/test_ui_theme.py and tests/test_project_workspace.py.
- The native Phase 2 Subtitle Review, Phase 3 Editing Review and Phase 4 AI Comedy Director UI smokes passed. The Director used the existing mock provider.
- Appearance on Apple Silicon is unverified on this host.
- Fourteen tests passed across Dependency Manager, minimum-size page rendering, Queue and Generated Clips.
