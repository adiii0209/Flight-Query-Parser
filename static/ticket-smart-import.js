// Smart Import on the tickets page: upload a ticket PDF or paste its text.
(function () {
    const style = document.createElement('style');
    style.textContent = `
        #smartImport { margin: auto; border: 0; border-radius: 20px; padding: 1.5rem; width: min(560px, 92vw);
            background: var(--bg-card, #fff); color: var(--text-primary, #0f172a);
            box-shadow: 0 24px 70px rgba(2, 6, 23, .3); }
        #smartImport::backdrop { background: rgba(2, 6, 23, .5); backdrop-filter: blur(4px); }
        #smartImport h3 { margin: 0; font-size: 1.2rem; }
        .si-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 1rem; }
        .si-tabs { display: flex; gap: .4rem; margin-bottom: 1rem; }
        .si-btn { border: 1px solid var(--border, #e2e8f0); background: transparent; color: inherit;
            border-radius: 10px; padding: .55rem 1rem; font: inherit; font-weight: 600; cursor: pointer; }
        .si-btn[aria-pressed="true"], .si-primary { background: #2563eb; border-color: #2563eb; color: #fff; }
        .si-btn:disabled { opacity: .55; cursor: default; }
        .si-drop { display: block; border: 2px dashed var(--border, #cbd5e1); border-radius: 14px;
            padding: 2.5rem 1rem; text-align: center; cursor: pointer; }
        .si-drop.over { border-color: #2563eb; }
        #smartImport textarea { width: 100%; box-sizing: border-box; min-height: 190px; padding: .8rem;
            border-radius: 12px; border: 1px solid var(--border, #cbd5e1); background: transparent;
            color: inherit; font: inherit; resize: vertical; }
        .si-status { min-height: 1.3em; margin: .8rem 0; font-size: .9rem; white-space: pre-line; }
        .si-status.error { color: #dc2626; }
        .si-foot { display: flex; justify-content: flex-end; }
    `;
    document.head.appendChild(style);

    const dialog = document.createElement('dialog');
    dialog.id = 'smartImport';
    dialog.setAttribute('aria-labelledby', 'siTitle');
    dialog.innerHTML = `
        <div class="si-head">
            <h3 id="siTitle">Smart Import</h3>
            <button type="button" class="si-btn" data-close aria-label="Close">&times;</button>
        </div>
        <div class="si-tabs">
            <button type="button" class="si-btn" data-tab="pdf" aria-pressed="true">PDF Upload</button>
            <button type="button" class="si-btn" data-tab="text" aria-pressed="false">Text Input</button>
        </div>
        <div data-pane="pdf">
            <label class="si-drop">
                <strong data-file-name>Drop flight ticket PDF here</strong><br>
                <span>or click to browse</span>
                <input type="file" accept="application/pdf,.pdf" hidden>
            </label>
        </div>
        <div data-pane="text" hidden>
            <textarea aria-label="Ticket text" placeholder="Paste the ticket or confirmation email text"></textarea>
        </div>
        <div class="si-status" role="status"></div>
        <div class="si-foot"><button type="button" class="si-btn si-primary" data-submit>Import ticket</button></div>
    `;
    document.body.appendChild(dialog);

    const $ = (selector) => dialog.querySelector(selector);
    const fileInput = $('input[type=file]');
    const textInput = $('textarea');
    const drop = $('.si-drop');
    const status = $('.si-status');
    const submit = $('[data-submit]');
    let tab = 'pdf';
    let file = null;
    let busy = false;

    function say(message, isError = false) {
        status.textContent = message;
        status.classList.toggle('error', isError);
    }

    function setFile(next) {
        file = next || null;
        $('[data-file-name]').textContent = file ? file.name : 'Drop flight ticket PDF here';
        say('');
    }

    window.openSmartImport = function () {
        if (!busy) {
            setFile(null);
            fileInput.value = '';
            textInput.value = '';
        }
        dialog.showModal();
    };

    $('[data-close]').addEventListener('click', () => dialog.close());
    dialog.querySelectorAll('[data-tab]').forEach((button) => button.addEventListener('click', () => {
        tab = button.dataset.tab;
        dialog.querySelectorAll('[data-tab]').forEach((b) => b.setAttribute('aria-pressed', String(b === button)));
        dialog.querySelectorAll('[data-pane]').forEach((p) => { p.hidden = p.dataset.pane !== tab; });
        say('');
    }));
    fileInput.addEventListener('change', () => setFile(fileInput.files[0]));
    ['dragover', 'dragleave', 'drop'].forEach((type) => drop.addEventListener(type, (event) => {
        event.preventDefault();
        drop.classList.toggle('over', type === 'dragover');
        if (type === 'drop') setFile(event.dataTransfer.files[0]);
    }));

    submit.addEventListener('click', async () => {
        const body = new FormData();
        if (tab === 'pdf') {
            if (!file) return say('Choose a PDF first.', true);
            body.append('file', file);
        } else {
            if (!textInput.value.trim()) return say('Paste the ticket text first.', true);
            body.append('text', textInput.value);
        }

        busy = true;
        submit.disabled = true;
        say('Reading the ticket… this can take up to a minute.');
        try {
            const response = await fetch('/api/tickets/smart-import', { method: 'POST', body });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) return say(data.error || `Import failed (${response.status}).`, true);

            const [first] = data.tickets;
            dialog.close();
            if (first.is_duplicate) {
                showToast('This ticket already exists. It is waiting under Duplicate Tickets.', 'warning');
                await loadNotifications({ force: true });
                return;
            }
            const unresolved = data.tickets.some((t) => t.airport_check?.status === 'unresolved');
            showToast(
                unresolved ? 'Ticket imported. Please check the highlighted airports.' : 'Ticket imported',
                unresolved ? 'warning' : 'success'
            );
            await loadTickets({ limit: INITIAL_TICKETS_BATCH_SIZE, notifyNewTickets: false });
            await openTicket(first.ticket_id);
        } catch (error) {
            console.error('Smart Import failed', error);
            say('Could not reach the server. Check the ticket list before trying again.', true);
        } finally {
            busy = false;
            submit.disabled = false;
        }
    });
})();
