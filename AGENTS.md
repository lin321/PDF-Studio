# Agent instructions for PDF Studio

## Project identity and environment

- This repository, `/Users/xiaoyi/workspace/ai/pdf`, is the active PDF Studio project.
- Use the `pdf-studio` Conda environment. Run project commands from this repository root.
- To run the desktop application on the Mac host, use `conda activate pdf-studio` and `python -m pdf_studio`.
- The old `PDF Editor` project/application (`local.pdfeditor`) is abandoned. Do not open, launch, edit, or test it.

## Virtual machine boundary

- Never start, wake, or interact with the user's Parallels/PD virtual machine.
- Perform project work and UI testing on the Mac host, against this repository's PDF Studio application.
- If the host/VM identity of a window or process is unclear, stop before interacting and verify the target.

## UI and functional verification

- For UI-related requests, do not treat passing unit tests as sufficient. Run the actual PDF Studio desktop application on the Mac host and perform manual-style interaction checks for layout, labels, focus, enabled/disabled and selected states, navigation, dialogs, cancellation, and visible results.
- Use a disposable PDF fixture or a copy in the project test area. Never edit or overwrite the user's original documents during manual testing. Verify changes, undo/redo, and save/reopen where applicable.
- Use UI automation to observe the actual rendered interface; supplement it with automated tests. Report any areas that could not be checked manually and why.
- For non-UI changes, run the relevant tests; run the full suite with `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests` when practical.

## Visual style and interaction design

- Keep the interface clean, compact, and consistent with PDF Studio's existing WPS-inspired desktop layout; use the project prototype and supplied screenshots as references, not as a pixel-perfect copy target.
- Follow the shared visual system in `src/pdf_studio/ui/localization.py`: white/light-neutral surfaces, muted gray borders and text, and the existing rose accent for focus, selection, and primary actions. Reuse shared styles and components instead of adding isolated dialog-specific palettes or default-looking native popups.
- Menus, dropdown lists, dialogs, and their input fields must match the main application. Align labels and controls, keep field heights and spacing consistent, and make dialogs balanced and compact; avoid oversized blank areas, cramped fields, clipping, and misaligned icons.
- Every interactive control must visibly communicate its current, selected, pressed, disabled, or focused state. Icons must be legible, appropriately sized, and centered in their buttons. Place navigation controls where they are easy to reach and visually balanced; keep the search previous/next controls centered and avoid placing them awkwardly in a top corner.
- Do not add decorative or misaligned arrows to the reading-mode selector. Keep menu labels concise; the page actions “插入空白页”, “导入页面”, “提取页面”, “替换页面”, and “删除页面” have no trailing ellipsis.
- During manual UI review, inspect the whole window and representative menus, dropdowns, dialogs, and text-entry forms at normal size. Check alignment, spacing, visual hierarchy, clipping, focus/selection feedback, and consistency across feature areas, not only whether controls respond.

## Project references

- Read `README.md`, `docs/product-design.md`, and `docs/wps-feature-matrix.md` for product scope and expected behavior before broad feature audits.
- Keep fixes and tests within this PDF Studio repository unless the user explicitly redirects the work.
