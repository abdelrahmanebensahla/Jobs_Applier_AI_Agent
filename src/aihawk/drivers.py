"""What code knows about one vendor's form, so that its form is filled, checked and confirmed with no model.

The one-pass fill (quickfill.py) reads the fields every form shares: inputs, lists, radio buttons, boxes and dropdowns drawn by
script. A vendor's driver adds what is its own:

- `extra`: a script that reads the vendor's own controls as fields of the kinds the pass fills. Ashby draws a yes or no
  question as two buttons; read as a "radio" field with the buttons as its options, it is answered by rule or from earlier
  answers and clicked like any radio button. An entry with "patch" corrects the field read at the same selector: its label
  and whether it is required, or with "drop" takes it out (Ashby's "Autofill from resume" upload).
- `unfilled`: a script that names the required questions still empty after the pass, in the vendor's own markup. The form
  goes to the agent with them named, rather than being sent and refused.
- `sure`: whether, once nothing is left, the form is ready to send with no agent looking.
- `next`, `submit` and `steps`: a form in steps is filled one step at a time, and the next step's control clicked, while
  nothing required is left; `submit` names the send control where it sits in a shadow root.
- `done_urls` and `done_texts`: what the page shows once an application went. After a send, a page that shows one of them
  (and no longer shows the send control, for a text) is confirmed by code, and the verifying model is not asked.

Anything a driver does not settle goes the old way: the model for unmatched questions, the agent for what is left, the
verifying model for a page it does not recognise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from aihawk.quickfill import CSS_PATH


@dataclass(frozen=True)
class Driver:
    vendor: str
    extra: str = ""
    unfilled: str = ""
    sure: bool = False
    done_urls: tuple[str, ...] = ()
    done_texts: tuple[str, ...] = ()
    # A form in steps: a script giving the selector of the control that goes to the next step ("" on the last), and of the
    # control that sends, where the page's own reading (quickfill.SUBMIT_CONTROL) cannot reach it.
    next: str = ""
    submit: str = ""
    steps: int = 1
    # A script giving what tells one step from the next (Workday's progress bar): after "next" is clicked, the next step is
    # waited for until it changes, since a step is saved before the next one is drawn.
    where: str = ""
    # A script `(wanted, first) => selector` naming the option to click in a list the vendor draws in shadow roots, for a
    # field its `extra` reads with `pick: true` (SmartRecruiters' city box); "" for the page-wide reading's own.
    pick: str = ""
    # What the vendor's page says when it turns a form away for now, before or after the send: nothing was sent, and the same
    # form may go another time. And its line naming a required field it holds empty, the field's name in group 1.
    busy_texts: tuple[str, ...] = ()
    missing_text: str = ""

    def busy(self, text: str) -> str:
        """The words of the page that say the site turned the form away for now, or "" when it says nothing of the kind."""
        said = " ".join(text.split())
        for pattern in self.busy_texts:
            if found := re.search(pattern, said, re.IGNORECASE):
                return found.group(0)
        return ""

    def missing(self, text: str) -> list[str]:
        """The required fields the page says it holds empty after a send, by the names it gives them, each once."""
        if not self.missing_text:
            return []
        return list(dict.fromkeys(name.strip() for name in re.findall(self.missing_text, text) if name.strip()))

    def confirmed(self, url: str, text: str, form_shown: bool) -> str:
        """The evidence that the page confirms a sent application, or "" when code cannot tell."""
        address = url.split("?", 1)[0].split("#", 1)[0].rstrip("/")
        for pattern in self.done_urls:
            if re.search(pattern, address):
                return f"the page moved to {address}"
        if form_shown:
            return ""
        said = " ".join(text.split())
        for pattern in self.done_texts:
            if found := re.search(pattern, said, re.IGNORECASE):
                return f'the page says "{found.group(0)}"'
        return ""


# Ashby's own markup, read from a live form on 2026-12-03. Its yes or no questions: a pair of buttons, "Yes" and "No", under the question's title. The chosen one carries a class
# with "active" or "selected" in it, or aria-pressed. Read as radio fields so the pass answers and clicks them.
ASHBY_YES_NO = (
    "(() => {"
    + CSS_PATH
    + r"""
  const clean = t => String(t || '').replace(/[✱*]/g, '').replace(/\s+/g, ' ').trim();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const chosen = b => b.getAttribute('aria-pressed') === 'true' || /active|selected|checked/i.test(String(b.className));
  const fields = [];
  const seen = new Set();
  for (const button of document.querySelectorAll('button')) {
    const box = button.parentElement;
    if (!box || seen.has(box)) continue;
    const buttons = Array.from(box.children).filter(el => el.tagName === 'BUTTON' && shown(el));
    const names = buttons.map(b => clean(b.innerText).toLowerCase());
    if (buttons.length !== 2 || names[0] !== 'yes' || names[1] !== 'no') continue;
    seen.add(box);
    const titled = 'label, legend, [class*=title], [id$=label]';
    const entry = box.closest('.ashby-application-form-field-entry, fieldset');
    const before = box.previousElementSibling;
    const title = box.querySelector(titled) || (entry && entry.querySelector(titled)) || (before && before.matches(titled) ? before : null);
    let raw = title && !title.contains(box) ? title.innerText : '';
    if (!raw) raw = Array.from(box.childNodes).filter(n => !(n.tagName === 'BUTTON')).map(n => n.textContent).join(' ');
    const required = /[*✱]\s*$/.test(String(raw).trim()) || !!(title && /required/i.test(String(title.className)));
    const options = buttons.map(b => ({ label: clean(b.innerText), selector: cssPath(b), checked: chosen(b) }));
    const now = options.filter(o => o.checked).map(o => o.label).join(' | ');
    fields.push({ kind: 'radio', label: clean(raw).slice(0, 200), selector: '', required, options, now });
  }
  // Ashby names a question in its entry's title, which is not always tied to the control (the location box has no id), and marks
  // it required with a class, not a star. The upload that autofills the form from a resume is not a field: left alone.
  for (const entry of document.querySelectorAll('.ashby-application-form-field-entry')) {
    const title = entry.querySelector('.ashby-application-form-question-title');
    if (!title) continue;
    const required = /required/i.test(String(title.className));
    for (const el of entry.querySelectorAll('input:not([type=radio]):not([type=checkbox]):not([type=hidden]), textarea, select'))
      fields.push({ patch: true, selector: cssPath(el), label: clean(title.innerText).slice(0, 200), required });
  }
  // A radio group's title carries "required" as a class: the group, read by its first button, is patched.
  for (const set of document.querySelectorAll('.ashby-application-form-input-radio-group')) {
    const title = set.querySelector('.ashby-application-form-question-title');
    const first = set.querySelector('input[type=radio]');
    if (title && first) fields.push({ patch: true, option: cssPath(first), label: clean(title.innerText).slice(0, 200), required: /required/i.test(String(title.className)) });
  }
  // A group of boxes names each box after its option, so the page reads as so many lone boxes: they are dropped and the group
  // is read as one "checkboxes" field under its title.
  for (const set of document.querySelectorAll('.ashby-application-form-input-checkbox-group')) {
    const title = set.querySelector('.ashby-application-form-question-title');
    const boxes = Array.from(set.querySelectorAll('input[type=checkbox]'));
    if (!title || !boxes.length) continue;
    const options = boxes.map(el => {
      const target = shown(el) ? el : (el.labels && el.labels[0]) || el;
      return { label: clean((el.labels && el.labels[0] && el.labels[0].innerText) || el.name), selector: cssPath(target), checked: el.checked };
    });
    for (const option of options) fields.push({ patch: true, drop: true, selector: option.selector });
    fields.push({ kind: 'checkboxes', label: clean(title.innerText).slice(0, 200), selector: '', required: /required/i.test(String(title.className)),
      options, now: options.filter(o => o.checked).map(o => o.label).join(' | ') });
  }
  for (const el of document.querySelectorAll('input[type=file]'))
    if (el.closest('[class*=autofill i]') || /autofill/i.test(String(el.parentElement && el.parentElement.innerText)))
      fields.push({ patch: true, drop: true, selector: cssPath(el) });
  return fields;
})()"""
)

# The required Ashby questions that show no answer: no text, no file, no choice made.
ASHBY_UNFILLED = r"""(() => {
  const clean = t => String(t || '').replace(/[✱*]/g, '').replace(/\s+/g, ' ').trim();
  const empty = [];
  for (const entry of document.querySelectorAll('.ashby-application-form-field-entry')) {
    const title = entry.querySelector('.ashby-application-form-question-title, label');
    if (!title || !(/required/i.test(String(title.className)) || /[*✱]\s*$/.test(title.innerText.trim()))) continue;
    const typed = Array.from(entry.querySelectorAll('input:not([type=radio]):not([type=checkbox]):not([type=file]), textarea, select')).some(el => el.value);
    const ticked = !!entry.querySelector('input:checked');
    const filed = Array.from(entry.querySelectorAll('input[type=file]')).some(el => el.files && el.files.length);
    const pressed = Array.from(entry.querySelectorAll('button')).some(b => b.getAttribute('aria-pressed') === 'true' || /active|selected/i.test(String(b.className)));
    const shownFile = /\.(pdf|docx?|txt|rtf)\b/i.test(entry.innerText);
    if (!(typed || ticked || filed || pressed || shownFile)) empty.push(clean(title.innerText).slice(0, 120));
  }
  return empty;
})()"""

# Greenhouse's own markup, read from a live form (job-boards.greenhouse.io) on 2026-12-03. Its file inputs are labelled by a
# visually hidden "Attach" label; the question ("Resume/CV", "Cover Letter") and whether it is required are on the group around
# them, through aria-labelledby and aria-required.
GREENHOUSE_FIELDS = (
    "(() => {"
    + CSS_PATH
    + r"""
  const clean = t => String(t || '').replace(/[\u2731*]/g, '').replace(/\s+/g, ' ').trim();
  const fields = [];
  for (const el of document.querySelectorAll('input[type=file]')) {
    const group = el.closest('[role=group][aria-labelledby]');
    if (!group) continue;
    const title = group.getAttribute('aria-labelledby').split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
    if (!clean(title)) continue;
    fields.push({ patch: true, selector: cssPath(el), label: clean(title).slice(0, 200),
      required: group.getAttribute('aria-required') === 'true' || /[*\u2731]\s*$/.test(title.trim()) });
  }
  return fields;
})()"""
)

# The required Greenhouse questions that show no answer, read from live forms on 2026-12-05. Each carries aria-required on
# itself (a text box, a React Select combobox) or on its group (an upload, a set of boxes). A combobox holds an answer only
# when its control shows a chosen value: the text typed into it is not one, and the city box clears what was typed when no
# place was picked, which the page refused ("Please enter your location") after a send code had taken for done.
GREENHOUSE_UNFILLED = r"""(() => {
  const clean = t => String(t || '').replace(/[✱*]/g, '').replace(/\s+/g, ' ').trim();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const nameOf = el => {
    const by = el.getAttribute('aria-labelledby');
    const text = (by && by.split(/\s+/).map(id => (document.getElementById(id) || {}).innerText || '').join(' '))
      || (el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || el.id;
    return clean(text).slice(0, 120);
  };
  const empty = [];
  for (const el of document.querySelectorAll('[aria-required=true]')) {
    if (el.matches('[role=group]')) {
      const file = el.querySelector('input[type=file]');
      if (file) { if (!((file.files && file.files.length) || /\.(pdf|docx?|txt|rtf|odt)\b/i.test(el.innerText))) empty.push(nameOf(el)); }
      else if (el.querySelector('input[type=checkbox], input[type=radio]') && !el.querySelector('input:checked')) empty.push(nameOf(el));
      continue;
    }
    if (!['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || !shown(el)) continue;
    if (el.type === 'checkbox' || el.type === 'radio') {
      if (!el.checked && !(el.name && document.querySelector('input[name="' + CSS.escape(el.name) + '"]:checked'))) empty.push(nameOf(el));
      continue;
    }
    if (el.getAttribute('role') === 'combobox') {
      const control = el.closest('[class*=control]');
      if (!(control && control.querySelector('[class*=single-value], [class*=multi-value]'))) empty.push(nameOf(el));
      continue;
    }
    if (!String(el.value || '').trim()) empty.push(nameOf(el));
  }
  return empty;
})()"""

# Lever's own markup, read from a live form (jobs.lever.co) on 2026-12-03. A custom question's title is a div of its own,
# not a label, and its radio buttons and boxes sit in no fieldset: they read as "cards[<uuid>][field0]". Each control under an
# application-question takes the title, and the red star after it marks it required.
LEVER_FIELDS = (
    "(() => {"
    + CSS_PATH
    + r"""
  const clean = t => String(t || '').replace(/[\u2731*]/g, '').replace(/\s+/g, ' ').trim();
  const fields = [];
  const done = new Set();
  for (const question of document.querySelectorAll('.application-question')) {
    const title = question.querySelector('.application-label .text') || question.querySelector('.application-label');
    if (!title || !clean(title.innerText)) continue;
    const label = clean(title.innerText).slice(0, 200);
    const required = !!question.querySelector('.application-label .required') || /[*\u2731]\s*$/.test(title.innerText.trim());
    for (const el of question.querySelectorAll('input, select, textarea')) {
      const type = (el.type || '').toLowerCase();
      if (['hidden', 'submit', 'button', 'file'].includes(type)) continue;
      if (type === 'radio' || type === 'checkbox') {
        if (done.has(el.name)) continue;
        done.add(el.name);
        fields.push({ patch: true, option: cssPath(el), selector: type === "checkbox" ? cssPath(el) : "", label, required });
        continue;
      }
      fields.push({ patch: true, selector: cssPath(el), label, required });
    }
  }
  return fields;
})()"""
)

# SmartRecruiters' "Easy apply" (oneclick-ui), read from a live form on 2026-12-03: web components (spl-input, spl-textarea,
# spl-phone-field, spl-dropzone) whose controls sit in open shadow roots, out of reach of document.querySelectorAll. Each host
# carries the question in its `label` attribute and `required` on itself; the control is reached with a selector that goes
# through the host ("spl-input#email-input >> input"). The phone field takes the national number: the dial code is its own
# list. The dropzone that autofills from a resume is left alone.
#
# The city box (seen live on 2026-12-05) is an spl-autocomplete[data-test=location-autocomplete], label "City": its input is
# typed into, and the places it looks up are drawn as spl-select-option hosts in its shadow root, each with the place's id as
# `value` ("US_NJ_CITY_jersey_city"), last of them "goToManualLocationMode". Its `value` is the place object once one is
# picked, null before. The resume dropzone's own input covers the box with opacity 0, so a click on its label lands on the
# input and the browser server refuses it: the chooser is opened by its wrapper (.c-spl-dropzone-wrapper). A file taken is
# listed in the host's `files` (its fileName) and the input is emptied, so the files are read there.
#
# Its last step, "Preliminary questions", was recorded on 2026-12-05 and its shadow roots read on the live page:
# sr-screening-questions-form draws each question in its own shadow root, as the same components, with the question's words in
# a `span[slot=label-content]` child rather than in `label`. A text question is an spl-input (spl-textarea) with the
# question's id; a yes or no question an spl-radio-group of spl-radio hosts, each with its option in `label`, picked by a
# click on the host and marked with aria-checked; a box, like the consent box under the questions, an spl-checkbox whose
# `value` is true once ticked. A list (spl-autocomplete), a file, a salary or a language question is not filled by code: when
# required and empty it is named for the agent (SMARTRECRUITERS_UNFILLED).
SMARTRECRUITERS_FIELDS = r"""(() => {
  const clean = t => String(t || '').replace(/[\u2731*]/g, '').replace(/\s+/g, ' ').trim();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const hostSelector = host => host.tagName.toLowerCase() + (host.id ? '#' + CSS.escape(host.id)
    : host.getAttribute('data-test') ? '[data-test="' + host.getAttribute('data-test') + '"]'
    : host.getAttribute('name') ? '[name="' + host.getAttribute('name') + '"]' : '');
  // A long text (the consent box's) keeps its start and its end, where it names what it is (privacy notice).
  const words = host => {
    const slotted = host.querySelector(':scope > [slot=label-content]');
    const text = clean(host.getAttribute('label') || (slotted && slotted.textContent) || '');
    return text.length > 200 ? text.slice(0, 120) + ' ... ' + text.slice(-75) : text;
  };
  const fields = [];
  // `within` is the component whose shadow root is walked: a box inside a city or phone component is that component's.
  const walk = (root, within) => {
    for (const host of root.querySelectorAll('*')) {
      if (!host.shadowRoot) continue;
      const tag = host.tagName.toLowerCase();
      if (tag === 'spl-select-option' || tag === 'spl-dropdown-item') continue;
      const label = words(host);
      const required = host.hasAttribute('required') && host.getAttribute('required') !== 'false';
      if (tag === 'spl-radio-group' && !within && label && shown(host)) {
        const options = Array.from(host.querySelectorAll(':scope > spl-radio')).filter(radio => radio.id)
          .map(radio => ({ label: clean(radio.getAttribute('label') || radio.textContent), selector: hostSelector(radio), checked: radio.getAttribute('aria-checked') === 'true' }));
        if (options.length) fields.push({ kind: 'radio', label: label.slice(0, 200), selector: '', required, options, now: options.filter(o => o.checked).map(o => o.label).join(' | ') });
      } else if (tag === 'spl-checkbox' && !within && label && shown(host) && hostSelector(host) !== tag) {
        fields.push({ kind: 'checkbox', label: label.slice(0, 200), selector: hostSelector(host), required, now: host.value === true || host.getAttribute('aria-checked') === 'true' ? 'yes' : '' });
      } else if ((tag === 'spl-input' || tag === 'spl-textarea') && !within && host.id) {
        const control = host.shadowRoot.querySelector('input, textarea');
        if (control && label && shown(host))
          fields.push({ kind: tag === 'spl-textarea' ? 'textarea' : 'text', label: label.slice(0, 200), selector: hostSelector(host) + ' >> ' + control.tagName.toLowerCase(), required, now: control.value || '' });
      } else if (tag === 'spl-phone-field' && host.id && shown(host)) {
        const inner = host.shadowRoot.querySelector('spl-input');
        const control = inner && inner.shadowRoot && inner.shadowRoot.querySelector('input');
        if (control) fields.push({ kind: 'text', national: true, label: label || 'Phone number', selector: hostSelector(host) + ' >> input[type=tel]', required, now: control.value || '' });
      } else if (tag === 'spl-autocomplete' && !within && host.getAttribute('data-test') === 'location-autocomplete' && shown(host)) {
        const inner = host.shadowRoot.querySelector('spl-input');
        const control = inner && inner.shadowRoot && inner.shadowRoot.querySelector('input');
        if (control) fields.push({ kind: 'choice', pick: true, label: label || 'City', selector: '[data-test="location-autocomplete"] >> input', required, options: [], now: host.value ? control.value || 'picked' : '' });
      } else if (tag === 'spl-dropzone' && host.getAttribute('data-test') === 'resume-upload' && shown(host)) {
        const control = host.shadowRoot.querySelector('input[type=file]');
        let listed = Array.isArray(host.files) ? host.files : [];
        if (!listed.length) { try { listed = JSON.parse(host.getAttribute('files') || '[]'); } catch (e) { listed = []; } }
        const named = (Array.isArray(listed) ? listed : []).map(f => f && (f.fileName || f.name)).filter(Boolean).join(', ');
        if (control) fields.push({ kind: 'file', label: 'Resume', selector: '[data-test="resume-upload"] >> .c-spl-dropzone-wrapper', required, opener: '', now: named || Array.from(control.files || []).map(f => f.name).join(', ') });
      }
      walk(host.shadowRoot, within || (['spl-autocomplete', 'spl-phone-field'].includes(tag) ? tag : ''));
    }
  };
  walk(document, '');
  return fields;
})()"""

# The footer's buttons: "Next" on every step but the last, the send control on the last. Each is an spl-button whose own
# button sits in its shadow root.
SMARTRECRUITERS_NEXT = r"""(() => {
  const hosts = Array.from(document.querySelectorAll('spl-button')).filter(h => h.offsetWidth || h.offsetHeight);
  const next = hosts.find(h => /^\s*next\s*$/i.test(h.innerText || h.textContent || ''));
  if (!next) return '';
  return next.getAttribute('data-test') ? 'spl-button[data-test="' + next.getAttribute('data-test') + '"] >> button' : 'spl-button:has-text("Next") >> button';
})()"""
# The place the city box offers for the answer: the one whose words are the answer, else start with it or with its first
# part ("Jersey City" of "Jersey City, NJ"), else the first offered; never the switch to typing the place by hand.
SMARTRECRUITERS_PICK = r"""((wanted, first) => {
  const box = document.querySelector('[data-test="location-autocomplete"]');
  if (!box || !box.shadowRoot) return '';
  const norm = t => String(t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const options = Array.from(box.shadowRoot.querySelectorAll('spl-select-option[value]'))
    .filter(o => o.getAttribute('value') !== 'goToManualLocationMode' && (o.offsetWidth || o.offsetHeight));
  const want = norm(wanted), head = want.split(',')[0].trim();
  const found = options.find(o => norm(o.innerText) === want) || options.find(o => norm(o.innerText).startsWith(want))
    || (head && options.find(o => norm(o.innerText).startsWith(head))) || (first ? options[0] : null);
  return found ? 'spl-select-option[value=' + JSON.stringify(found.getAttribute('value')) + ']' : '';
})"""
SMARTRECRUITERS_SUBMIT = r"""(() => {
  const host = document.querySelector('[data-test=footer-submit]');
  return host && (host.offsetWidth || host.offsetHeight) ? '[data-test=footer-submit] >> button' : '';
})()"""

# The required questions the page shows that hold no answer, in any shadow root: each component gives what it holds as its
# `value` ("" or false or an empty list when nothing). A component that does not say (undefined) is not counted, nor the parts
# the pass reads its own way (the resume dropzone, the phone field) or a box inside another component.
SMARTRECRUITERS_UNFILLED = r"""(() => {
  const clean = t => String(t || '').replace(/[✱*]/g, '').replace(/\s+/g, ' ').trim();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const empty = [];
  const walk = (root, within) => {
    for (const host of root.querySelectorAll('*')) {
      if (!host.shadowRoot) continue;
      const tag = host.tagName.toLowerCase();
      const required = host.hasAttribute('required') && host.getAttribute('required') !== 'false';
      if (required && !within && tag.startsWith('spl-') && !['spl-button', 'spl-dropzone', 'spl-phone-field'].includes(tag) && shown(host)) {
        const value = host.value;
        if (value === '' || value === false || value === null || (Array.isArray(value) && !value.length)) {
          const slotted = host.querySelector(':scope > [slot=label-content]');
          empty.push(clean(host.getAttribute('label') || (slotted && slotted.textContent) || host.getAttribute('aria-label') || host.id).slice(0, 120));
        }
      }
      walk(host.shadowRoot, within || (['spl-autocomplete', 'spl-phone-field', 'spl-multiselect-autocomplete'].includes(tag) ? tag : ''));
    }
  };
  walk(document, '');
  return empty;
})()"""

# Workday's application steps, as recorded on a live application (eBay's, 2026-12-05, sent by the person by hand): "My
# Information", "My Experience", "Application Questions", "Voluntary Disclosures", "Self Identify", "Review". Every question
# sits in a box whose data-automation-id starts "formField-", titled by its label, a star in an <abbr> when it is required.
# What it holds is one of:
# - a button with aria-haspopup=listbox, showing "Select One" or the option chosen: opened, it draws [role=option] items;
# - a search list (multiselectInputContainer): an input searched on Enter, the choices kept as pills (selectedItem, which
#   carry role=option too);
# - a date as boxes for its month, day and year (dateSectionMonth-input...), the value shown beside each (…-display);
# - a group of boxes (the disability form's three), a single box (the terms), text inputs and text areas;
# - a file upload: a hidden input, opened by the "Select files" button, the uploaded names listed under it.
# Each box is read here as one field, and what the page-wide reading took from it is dropped.
WORKDAY_FIELDS = (
    "(() => {"
    + CSS_PATH
    + r"""
  const clean = t => String(t || '').replace(/[✱*]/g, '').replace(/\s+/g, ' ').trim();
  const shown = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  const typeOf = el => (el.type || '').toLowerCase();
  const fields = [];
  const drop = el => {
    const target = ['checkbox', 'radio'].includes(typeOf(el)) && !shown(el) ? ((el.labels && el.labels[0]) || el) : el;
    fields.push({ patch: true, drop: true, selector: cssPath(target) }, { patch: true, drop: true, option: cssPath(target) });
  };
  const optionOf = el => ({ label: clean((el.labels && el.labels[0] && el.labels[0].innerText) || el.getAttribute('aria-label') || el.value),
    selector: cssPath(shown(el) ? el : (el.labels && el.labels[0]) || el), checked: el.checked });
  for (const box of document.querySelectorAll('[data-automation-id^="formField-"]')) {
    const controls = Array.from(box.querySelectorAll('input, select, textarea'));
    // Dropped even where the box is not shown: the page-wide reading takes a file input whether it shows or not.
    controls.forEach(drop);
    if (!shown(box) || (box.parentElement && box.parentElement.closest('[data-automation-id^="formField-"]'))) continue;
    const title = box.querySelector('label, legend');
    const raw = title ? title.innerText : '';
    const named = clean(raw).slice(0, 200);
    const key = (box.getAttribute('data-fkit-id') || '') + ' ' + (box.getAttribute('data-automation-id') || '');
    const required = /[*✱]\s*$/.test(String(raw).trim()) || !!(title && title.querySelector('abbr'))
      || controls.some(el => el.required || el.getAttribute('aria-required') === 'true');
    const menu = box.querySelector('button[aria-haspopup=listbox]');
    const search = box.querySelector('[data-automation-id=multiselectInputContainer] input');
    const parts = {};
    for (const el of box.querySelectorAll('input[data-automation-id^=dateSection]')) {
      const which = (String(el.getAttribute('data-automation-id')).match(/^dateSection(Month|Day|Year)-input$/) || [])[1];
      if (which) parts[which.toLowerCase()] = cssPath(el);
    }
    const order = ['month', 'day', 'year'].filter(part => parts[part]);
    const ticks = controls.filter(el => typeOf(el) === 'checkbox');
    const radios = controls.filter(el => typeOf(el) === 'radio');
    const file = box.querySelector('input[type=file]');
    if (menu) {
      const now = clean(menu.innerText);
      fields.push({ kind: 'choice', menu: true, label: named, selector: cssPath(menu), options: [],
        required: required || /\brequired$/i.test(menu.getAttribute('aria-label') || ''), now: /^select one$/i.test(now) ? '' : now });
    } else if (search) {
      const pills = Array.from(box.querySelectorAll('[data-automation-id=selectedItem]')).map(el => clean(el.innerText)).filter(Boolean);
      fields.push({ kind: 'choice', search: true, label: named, selector: cssPath(search), required, options: [], now: pills.join(' | ') });
    } else if (order.length) {
      const showing = order.map(part => clean((box.querySelector('[data-automation-id=dateSection' + part[0].toUpperCase() + part.slice(1) + '-display]') || {}).innerText));
      fields.push({ kind: 'date', label: named, selector: parts[order[0]], parts, required,
        format: order.map(part => ({ month: 'MM', day: 'DD', year: 'YYYY' })[part]).join('/'),
        now: showing.every(text => /^\d+$/.test(text)) ? showing.join('/') : '' });
    } else if (file) {
      const names = Array.from(box.querySelectorAll('[data-automation-id=file-upload-item-name]')).map(el => clean(el.innerText)).filter(Boolean);
      const opener = box.querySelector('[data-automation-id=select-files]');
      fields.push({ kind: 'file', label: /resume|\bcv\b/i.test(key + ' ' + named) ? 'Resume/CV' : named, selector: cssPath(file),
        opener: opener ? cssPath(opener) : '', required, now: names.join(', ') });
    } else if (ticks.length > 1 || radios.length) {
      const options = (ticks.length > 1 ? ticks : radios).map(optionOf);
      // The disability form asks "Please check one of the boxes below": its key says what the boxes are about.
      const label = /disabilit/i.test(key) && !/disabilit/i.test(named) ? 'Disability status: ' + named : named;
      fields.push({ kind: ticks.length > 1 ? 'checkboxes' : 'radio', label, selector: '', required, options,
        now: options.filter(option => option.checked).map(option => option.label).join(' | ') });
    } else if (ticks.length === 1) {
      const option = optionOf(ticks[0]);
      fields.push({ kind: 'checkbox', label: named || option.label, selector: option.selector, required, now: ticks[0].checked ? 'yes' : '' });
    } else {
      for (const el of controls) {
        if (!shown(el) || ['hidden', 'submit', 'button', 'file', 'checkbox', 'radio'].includes(typeOf(el)) || el.getAttribute('data-automation-id') === 'beecatcher') continue;
        const own = clean((el.labels && el.labels[0] && el.labels[0].innerText) || '') || named;
        // The phone number goes without its dial code, which is a list of its own ("Country Phone Code").
        fields.push({ kind: el.tagName === 'TEXTAREA' ? 'textarea' : 'text', label: own.slice(0, 200), selector: cssPath(el), now: el.value || '',
          required: required || el.required || el.getAttribute('aria-required') === 'true', national: /phoneNumber$/.test(el.id) });
      }
    }
  }
  return fields;
})()"""
)

# The footer's button: "Save and Continue" on every step but the last, "Submit" on Review.
WORKDAY_FOOTER = r"""((sends) => {
  for (const id of ['pageFooterNextButton', 'bottom-navigation-next-button']) {
    const el = document.querySelector('[data-automation-id="' + id + '"]');
    if (el && (el.offsetWidth || el.offsetHeight) && /submit/i.test(el.innerText || '') === sends) return '[data-automation-id="' + id + '"]';
  }
  return '';
})"""
WORKDAY_NEXT = WORKDAY_FOOTER + "(false)"
WORKDAY_SUBMIT = WORKDAY_FOOTER + "(true)"
# The step showing: the progress bar's active item ("current step 2 of 6 My Experience").
WORKDAY_STEP = r"""(() => {
  const step = document.querySelector('[data-automation-id=progressBarActiveStep]');
  return step ? step.innerText.replace(/\s+/g, ' ').trim() : '';
})()"""

DRIVERS: dict[str, Driver] = {
    # Sure: each step is checked by Workday itself on "Save and Continue", which does not move while a required question is
    # empty; one that does not move goes to the agent. Once sent, Candidate Home opens at /jobTasks/completed/application
    # over a dialog titled "Application Submitted".
    "workday": Driver(
        "workday",
        extra=WORKDAY_FIELDS,
        sure=True,
        next=WORKDAY_NEXT,
        submit=WORKDAY_SUBMIT,
        steps=8,
        where=WORKDAY_STEP,
        done_urls=(r"/jobTasks/completed/application$",),
        done_texts=(r"application submitted", r"thank(s| you) for applying"),
    ),
    # Sure: every question of "Preliminary questions" is read, or named for the agent when the pass cannot fill it. Sent, the
    # page moves to .../success and says "Application submitted!".
    "smartrecruiters": Driver(
        "smartrecruiters",
        extra=SMARTRECRUITERS_FIELDS,
        unfilled=SMARTRECRUITERS_UNFILLED,
        sure=True,
        done_urls=(r"/oneclick-ui/.*/success$",),
        done_texts=(r"application submitted",),
        next=SMARTRECRUITERS_NEXT,
        submit=SMARTRECRUITERS_SUBMIT,
        steps=4,
        pick=SMARTRECRUITERS_PICK,
    ),
    "lever": Driver(
        "lever",
        extra=LEVER_FIELDS,
        sure=True,
        done_urls=(r"/thanks$",),
        done_texts=(r"application submitted",),
    ),
    "greenhouse": Driver(
        "greenhouse",
        extra=GREENHOUSE_FIELDS,
        unfilled=GREENHOUSE_UNFILLED,
        sure=True,
        done_urls=(r"/confirmation$",),
        done_texts=(r"thank(s| you) for (applying|your application)", r"application has been (received|submitted)"),
    ),
    "ashby": Driver(
        "ashby",
        extra=ASHBY_YES_NO,
        unfilled=ASHBY_UNFILLED,
        sure=True,
        done_texts=(r"application was successfully submitted", r"thank(s| you) for applying"),
        # Ashby's words on 2026-12-05, with 8 of its forms open at once: in place of the form, after the send, and beside an upload.
        busy_texts=(
            r"application submission is unavailable at this time",
            r"there was a problem with the network connection",
            r"\S+ failed to upload",
        ),
        # Under "Your form needs corrections", one line for each field: "Missing entry for required field: Email".
        missing_text=r"Missing entry for required field: ([^\n]+)",
    ),
}


def driver_for(vendor: str) -> Driver | None:
    return DRIVERS.get(vendor)
