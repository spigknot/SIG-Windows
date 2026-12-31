"""Cópia, prévia, visualização e gravação de documentos. Mensagens tratadas na thread Tk."""
import os
import webbrowser
from pathlib import Path
from tkinter import messagebox

from PIL import Image, ImageTk


def document_clipboard_ready(self, message):
    _, elapsed = message[1:]
    self._set_document_copy_progress(False)
    self.live_document_copy_button.configure(state="normal")
    self._finish_activity_step("document:copy", float(elapsed))
    self.assistant_task_states["document_copy"] = "done"
    self.assistant_task_elapsed["document_copy"] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(f"Cópia requisitada ({float(elapsed):.1f}s)", log=False)


def document_clipboard_error(self, message):
    detail, elapsed = message[1:]
    self._set_document_copy_progress(False)
    self.live_document_copy_button.configure(state="normal")
    self._finish_activity_step("document:copy", float(elapsed), error=detail)
    self.assistant_task_states["document_copy"] = "error"
    self.assistant_task_elapsed["document_copy"] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(
        f"Cópia ERRO ({float(elapsed):.1f}s): {detail}",
        log=False,
    )
    messagebox.showerror(
        "Copiar documento",
        "Não consegui copiar mantendo a formatação do Word.\n\n"
        f"Detalhe: {detail}",
        parent=self.root,
    )


def document_preview_render_ready(self, message):
    generation, preview_path, image_path, pages, page_regions, open_after, elapsed = message[1:]
    if generation == self.document_preview_generation:
        preview_path = Path(preview_path)
        image_path = Path(image_path)
        self.last_generated_document_preview_path = preview_path
        self.last_generated_document_preview_image_path = image_path
        self.live_document_zoom_combo.configure(state="readonly")
        self._show_embedded_document_preview(
            image_path,
            int(pages),
            list(page_regions),
        )
        self._finish_activity_step("preview", float(elapsed))
        self._set_activity_status(f"Preview requisitado ({float(elapsed):.1f}s)", log=False)
        if open_after:
            try:
                preview_url = preview_path.resolve().as_uri() + "#zoom=100"
                opened = webbrowser.open_new(preview_url)
                if not opened and os.name == "nt":
                    os.startfile(preview_path)
            except Exception as exc:
                messagebox.showerror(
                    "Visualizar documento",
                    f"Não consegui abrir a visualização.\n\nDetalhe: {exc}",
                    parent=self.root,
                )


def document_preview_render_error(self, message):
    generation, detail, open_after, elapsed = message[1:]
    if generation == self.document_preview_generation:
        self._finish_activity_step("preview", float(elapsed), error=detail)
        self.live_document_zoom_combo.configure(state="disabled")
        self.document_preview_page_var.set("Prévia indisponível.")
        self._set_embedded_document_preview_message(
            "Não foi possível carregar a visualização."
        )
        self._set_activity_status(
            f"Preview ERRO ({float(elapsed):.1f}s): {detail}",
            log=False,
        )
        if open_after:
            messagebox.showerror(
                "Visualizar documento",
                f"Não consegui gerar a visualização.\n\nDetalhe: {detail}",
                parent=self.root,
            )


def document_save_ready(self, message):
    destination_path, elapsed = message[1:]
    self.live_document_save_button.configure(state="normal")
    destination_path = Path(destination_path)
    save_task = getattr(self, "_active_document_save_task", "document_save_docx")
    step_key = "document:save:docx" if save_task == "document_save_docx" else "document:save:pdf"
    self._finish_activity_step(step_key, float(elapsed))
    self.assistant_task_states[save_task] = "done"
    self.assistant_task_elapsed[save_task] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(f"Salvamento requisitado ({float(elapsed):.1f}s)", log=False)


def document_save_error(self, message):
    detail, elapsed = message[1:]
    self.live_document_save_button.configure(state="normal")
    save_task = getattr(self, "_active_document_save_task", "document_save_docx")
    step_key = "document:save:docx" if save_task == "document_save_docx" else "document:save:pdf"
    self._finish_activity_step(step_key, float(elapsed), error=detail)
    self.assistant_task_states[save_task] = "error"
    self.assistant_task_elapsed[save_task] = float(elapsed)
    self._render_assistant_progress()
    self._set_activity_status(
        f"Salvar ERRO ({float(elapsed):.1f}s): {detail}",
        log=False,
    )
    messagebox.showerror(
        "Salvar documento",
        f"Não consegui salvar o documento.\n\nDetalhe: {detail}",
        parent=self.root,
    )


def document_viewer_ready(self, message):
    viewer, canvas, image_path, page_regions = message[1:]
    if not viewer.winfo_exists():
        return
    try:
        with Image.open(image_path) as source:
            source_image = source.convert("RGB")
        photo = ImageTk.PhotoImage(source_image)
        source_image.close()
        canvas.delete("all")
        canvas.create_image(2, 2, image=photo, anchor="nw")
        canvas._viewer_photo = photo
        canvas.configure(
            scrollregion=(0, 0, photo.width() + 4, photo.height() + 4)
        )
        viewer.update_idletasks()
        first_page_height = (
            page_regions[0][1] - page_regions[0][0]
            if page_regions
            else photo.height()
        )
        screen_w = viewer.winfo_screenwidth()
        screen_h = viewer.winfo_screenheight()
        target_w = min(screen_w - 80, photo.width() + 34)
        target_h = min(screen_h - 120, first_page_height + 30)
        viewer.geometry(f"{max(320, target_w)}x{max(240, target_h)}")
    except Exception as exc:
        canvas.delete("all")
        canvas.create_text(
            300,
            230,
            text=f"Não foi possível abrir a visualização.\n{exc}",
            fill="#b3261e",
            width=420,
        )


def document_viewer_error(self, message):
    viewer, canvas, detail = message[1:]
    if viewer.winfo_exists():
        canvas.delete("all")
        canvas.create_text(
            300,
            230,
            text=f"Não foi possível gerar a visualização.\n\n{detail}",
            fill="#b3261e",
            width=420,
        )
