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
# list. The city box and the dropzone that autofills from a resume are left alone.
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
      } else if (tag === 'spl-dropzone' && host.getAttribute('data-test') === 'resume-upload' && shown(host)) {
        const control = host.shadowRoot.querySelector('input[type=file]');
        const named = /\.(pdf|docx?|txt|rtf|odt)\b/i.test(host.innerText || '') ? 'attached' : '';
        if (control) fields.push({ kind: 'file', label: 'Resume', selector: hostSelector(host) + ' >> input[type=file]', required, opener: '', now: named || Array.from(control.files || []).map(f => f.name).join(', ') });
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

DRIVERS: dict[str, Driver] = {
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
    ),
}


def driver_for(vendor: str) -> Driver | None:
    return DRIVERS.get(vendor)
