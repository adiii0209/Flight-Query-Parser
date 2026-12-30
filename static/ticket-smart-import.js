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

        #smartImport[open] { animation: si-pop .35s cubic-bezier(.2, .9, .3, 1.2); }
        #smartImport[open]::backdrop { animation: si-fade .25s ease; }
        [data-pane]:not([hidden]) { animation: si-rise .25s ease; }
        .si-btn { transition: transform .15s ease, box-shadow .2s ease, background-color .2s ease, color .2s ease; }
        .si-btn:not(:disabled):hover { transform: translateY(-1px); }
        .si-btn:not(:disabled):active { transform: scale(.96); }
        .si-primary:not(:disabled):hover { box-shadow: 0 8px 20px rgba(37, 99, 235, .35); }
        .si-drop { transition: border-color .2s ease, background-color .2s ease, transform .2s ease; }
        .si-drop:hover, .si-drop.over { border-color: #2563eb; background: rgba(37, 99, 235, .06); }
        .si-drop.over { transform: scale(1.02); }
        .si-drop.ready { border-style: solid; border-color: #10b981; background: rgba(16, 185, 129, .07); }
        .si-icon { display: block; margin: 0 auto .6rem; width: 40px; height: 40px; color: #2563eb;
            animation: si-float 2.6s ease-in-out infinite; }
        .si-drop.ready .si-icon { color: #10b981; animation: si-pop .35s ease; }
        .si-status.error { animation: si-shake .35s ease; }

        .si-stage { text-align: center; padding: 1.5rem 0 1rem; animation: si-rise .25s ease; }
        .si-stage[hidden] { display: none; }
        .si-stage svg { width: 100%; max-width: 340px; height: auto; overflow: visible; }
        .si-route { fill: none; stroke: #93c5fd; stroke-width: 2; stroke-dasharray: 6 7; animation: si-dash .8s linear infinite; }
        .si-dot { fill: #2563eb; transform-box: fill-box; transform-origin: center; animation: si-pulse 1.4s ease-in-out infinite; }
        .si-plane { fill: #2563eb; }
        .si-step { font-weight: 600; margin-top: .9rem; animation: si-rise .3s ease; }
        .si-check circle, .si-check path { fill: none; stroke: #10b981; stroke-width: 4; stroke-linecap: round;
            stroke-linejoin: round; stroke-dasharray: 200; stroke-dashoffset: 200; animation: si-draw .6s ease forwards; }
        .si-check path { animation-delay: .25s; }
        .si-stage .si-check { width: 84px; }

        @keyframes si-pop { from { opacity: 0; transform: translateY(14px) scale(.94); } }
        @keyframes si-fade { from { opacity: 0; } }
        @keyframes si-rise { from { opacity: 0; transform: translateY(8px); } }
        @keyframes si-float { 50% { transform: translateY(-6px); } }
        @keyframes si-shake { 25% { transform: translateX(-6px); } 75% { transform: translateX(6px); } }
        @keyframes si-dash { to { stroke-dashoffset: -13; } }
        @keyframes si-pulse { 50% { transform: scale(1.5); opacity: .6; } }
        @keyframes si-draw { to { stroke-dashoffset: 0; } }
        @media (prefers-reduced-motion: reduce) {
            #smartImport *, #smartImport[open], #smartImport[open]::backdrop { animation-duration: .01ms !important;
                animation-iteration-count: 1 !important; transition: none !important; }
            .si-plane { display: none; }
        }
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
                <svg class="si-icon" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/><path data-icon-mark d="M12 18v-6m-3 3 3-3 3 3"/>
                </svg>
                <strong data-file-name>Drop flight ticket PDF here</strong><br>
                <span>or click to browse</span>
                <input type="file" accept="application/pdf,.pdf" hidden>
            </label>
        </div>
        <div data-pane="text" hidden>
            <textarea aria-label="Ticket text" placeholder="Paste the ticket or confirmation email text"></textarea>
        </div>
        <div class="si-stage" data-stage="busy" role="status" hidden>
            <svg viewBox="0 0 320 90" aria-hidden="true">
                <path class="si-route" d="M20 70 Q160 -20 300 70"/>
                <circle class="si-dot" cx="20" cy="70" r="5"/><circle class="si-dot" cx="300" cy="70" r="5"/>
                <path class="si-plane" d="M12 0 2-2.500-6-12h-3l4 10-7-.5-3-3h-2l2 6-2 6h2l3-3 7-.5-4 10h3l8-9.500z">
                    <animateMotion dur="2.4s" repeatCount="indefinite" rotate="auto" path="M20 70 Q160 -20 300 70"/>
                </path>
            </svg>
            <div class="si-step"></div>
        </div>
        <div class="si-stage" data-stage="done" role="status" hidden>
            <svg class="si-check" viewBox="0 0 64 64" aria-hidden="true"><circle cx="32" cy="32" r="29"/><path d="M19 33l9 9 17-19"/></svg>
            <div class="si-step">Ticket imported</div>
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

    const steps = ['Reading the ticket…', 'Finding flights and passengers…', 'Checking the airports…', 'Nearly there, this can take up to a minute…'];
    let stepTimer = null;

    // 'busy' or 'done' replaces the form; anything else shows the form again.
    function showStage(name) {
        dialog.querySelectorAll('[data-stage]').forEach((node) => { node.hidden = node.dataset.stage !== name; });
        const form = name !== 'busy' && name !== 'done';
        $('.si-tabs').hidden = !form;
        $('.si-foot').hidden = !form;
        dialog.querySelectorAll('[data-pane]').forEach((p) => { p.hidden = !form || p.dataset.pane !== tab; });
        $('.si-tabs').style.display = form ? '' : 'none';
        $('.si-foot').style.display = form ? '' : 'none';

        clearInterval(stepTimer);
        if (name !== 'busy') return;
        const label = $('[data-stage="busy"] .si-step');
        let index = 0;
        label.textContent = steps[0];
        stepTimer = setInterval(() => {
            index = Math.min(index + 1, steps.length - 1);
            label.textContent = steps[index];
        }, 4000);
    }

    function setFile(next) {
        file = next || null;
        drop.classList.toggle('ready', !!file);
        $('[data-icon-mark]').setAttribute('d', file ? 'm8.5 15 2.500 2.500 4.500-5' : 'M12 18v-6m-3 3 3-3 3 3');
        $('[data-file-name]').textContent = file ? file.name : 'Drop flight ticket PDF here';
        say('');
    }

    window.openSmartImport = function () {
        if (!busy) {
            showStage('form');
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
        say('');
        showStage('busy');
        try {
            const response = await fetch('/api/tickets/smart-import', { method: 'POST', body });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) return say(data.error || `Import failed (${response.status}).`, true);

            const [first] = data.tickets;
            if (!first.is_duplicate && dialog.open) {
                showStage('done');
                await new Promise((resolve) => setTimeout(resolve, 1100));
            }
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
            // After an error the form comes back, with what was typed still there.
            if (!$('[data-stage="busy"]').hidden) showStage('form');
        }
    });
})();
