interface ArtifactPage {
  text: string;
  next_offset: number;
  eof: boolean;
}

/** Own one artifact cursor and cancel reads when its dialog closes. */
export function openArtifactDialog(agentId: string, reference: string): void {
  const dialog = document.createElement('dialog');
  dialog.className = 'dialog';
  dialog.setAttribute('aria-label', 'Saved artifact');
  dialog.innerHTML = `
    <div class="dialog-form">
      <h2 class="dialog-title">Saved artifact</h2>
      <div class="data-block artifact-output"></div>
      <p class="form-error" role="alert"></p>
      <div class="dialog-actions">
        <button class="button secondary" type="button" data-more>Load more</button>
        <button class="button" type="button" data-close>Close</button>
      </div>
    </div>`;
  const output = dialog.querySelector<HTMLElement>('.artifact-output')!;
  const errorText = dialog.querySelector<HTMLElement>('.form-error')!;
  const more = dialog.querySelector<HTMLButtonElement>('[data-more]')!;
  const requests = new AbortController();
  let offset = 0;

  async function loadMore(): Promise<void> {
    more.disabled = true;
    more.textContent = 'Loading…';
    errorText.textContent = '';
    try {
      const query = new URLSearchParams({ offset: String(offset), limit: '12000' });
      const response = await fetch(
        `/api/agents/${encodeURIComponent(agentId)}/artifacts/${encodeURIComponent(reference)}?${query}`,
        { signal: requests.signal },
      );
      if (!response.ok) throw new Error(`Cannot read artifact (${response.status}).`);
      const page = await response.json() as ArtifactPage;
      if (requests.signal.aborted) return;
      // Python supplies the cursor in Unicode code points, not UTF-16 units.
      output.textContent += page.text;
      offset = page.next_offset;
      more.hidden = page.eof;
      more.textContent = 'Load more';
    } catch (error) {
      if (requests.signal.aborted) return;
      errorText.textContent = error instanceof Error ? error.message : String(error);
      more.textContent = 'Try again';
    } finally {
      more.disabled = false;
    }
  }

  more.addEventListener('click', () => void loadMore());
  dialog.querySelector('[data-close]')!.addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) dialog.close();
  });
  dialog.addEventListener('close', () => {
    requests.abort();
    dialog.remove();
  }, { once: true });
  document.body.append(dialog);
  dialog.showModal();
  void loadMore();
}
