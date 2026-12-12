import { $, escapeHtml, icon } from './dom';

export function openDialog(
  title: string,
  description: string,
  fields: string,
  submitLabel: string,
  onSubmit: (data: FormData) => Promise<void>,
  layout: 'center' | 'task' = 'center',
): void {
  const dialog = $('#dialog') as HTMLDialogElement;
  const content = $('#dialog-content');
  dialog.dataset.layout = layout;
  content.innerHTML = `
    <div class="dialog-header">
      <div>
        <h2 class="dialog-title" id="dialog-title">${escapeHtml(title)}</h2>
        ${description ? `<p class="dialog-copy">${escapeHtml(description)}</p>` : ''}
      </div>
      <button class="dialog-close" type="button" data-close-dialog aria-label="Close dialog">${icon('close')}</button>
    </div>
    <div class="dialog-body">${fields}</div>
    <div class="dialog-footer">
      <div class="form-error" id="form-error" aria-live="polite"></div>
      <div class="dialog-actions">
        ${submitLabel === 'Close' ? '' : '<button class="button secondary" type="button" data-close-dialog>Close</button>'}
        <button class="button" type="submit" id="dialog-submit">${escapeHtml(submitLabel)}</button>
      </div>
    </div>`;
  const form = $('#dialog-form') as HTMLFormElement;
  const submit = $('#dialog-submit') as HTMLButtonElement;
  const errorText = $('#form-error');
  form.onsubmit = async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = 'Working…';
    errorText.textContent = '';
    try {
      await onSubmit(new FormData(form));
      if (submit.isConnected) dialog.close();
    } catch (error) {
      errorText.textContent = error instanceof Error ? error.message : String(error);
      submit.disabled = false;
      submit.textContent = submitLabel;
    }
  };
  dialog.showModal();
  content.querySelector<HTMLInputElement | HTMLTextAreaElement>('input:not([type=checkbox], [readonly]), textarea')?.focus();
}

export function textField(
  id: string,
  label: string,
  placeholder: string,
  value = '',
  multiline = false,
  required = false,
  { readOnly = false }: { readOnly?: boolean } = {},
): string {
  const attributes = `name="${id}" id="${id}" placeholder="${escapeHtml(placeholder)}" ${readOnly ? 'readonly' : required ? 'required' : ''}`;
  const control = multiline
    ? `<textarea class="field" ${attributes}>${escapeHtml(value)}</textarea>`
    : `<input class="field" ${attributes} value="${escapeHtml(value)}" />`;
  return `
    <div class="form-field">
      <label for="${id}">${escapeHtml(label)}</label>
      ${control}
      <span class="helper-slot"></span>
    </div>`;
}
