/* ScAdmin · small progressive enhancements. Everything still works without JavaScript. */
document.addEventListener('DOMContentLoaded', function () {
  // Mobile drawer
  document.querySelectorAll('[data-drawer-toggle]').forEach(function (btn) {
    btn.addEventListener('click', function () { document.body.classList.toggle('drawer-open'); });
  });
  var scrim = document.querySelector('.scrim');
  if (scrim) scrim.addEventListener('click', function () { document.body.classList.remove('drawer-open'); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') document.body.classList.remove('drawer-open');
  });

  // Show / hide password
  document.querySelectorAll('[data-toggle-password]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var input = document.getElementById(btn.getAttribute('data-toggle-password'));
      if (!input) return;
      input.type = input.type === 'password' ? 'text' : 'password';
      btn.setAttribute('aria-pressed', input.type === 'text');
    });
  });

  // Sign-in step 1: "Continue" wakes up once an account type is chosen
  document.querySelectorAll('[data-role-form]').forEach(function (form) {
    var btn = form.querySelector('[data-role-continue]');
    if (!btn) return;
    var sync = function () { btn.disabled = !form.querySelector('input[name="role"]:checked'); };
    form.addEventListener('change', sync);
    sync();
  });

  // School logo: preview the chosen picture before saving
  document.querySelectorAll('[data-logo-input]').forEach(function (input) {
    var img = document.querySelector('[data-logo-preview]');
    var note = document.querySelector('[data-logo-note]');
    input.addEventListener('change', function () {
      var f = input.files && input.files[0];
      if (!f) return;
      var ok = ['image/png', 'image/jpeg', 'image/webp'].indexOf(f.type) !== -1;
      if (!ok || f.size > 2 * 1024 * 1024) {
        if (note) note.textContent = !ok ? 'Choose a PNG, JPG or WebP picture.' : 'That picture is over 2 MB. Choose a smaller one.';
        if (note) note.classList.add('error');
        input.value = '';
        return;
      }
      if (note) { note.textContent = 'Preview: save to use this logo.'; note.classList.remove('error'); }
      if (img) {
        img.src = URL.createObjectURL(f);
        img.hidden = false;
        var initial = document.querySelector('[data-logo-initial]');
        if (initial) initial.hidden = true;
      }
    });
  });

  // Attendance: "Mark all present" and live counters
  var attForm = document.querySelector('[data-attendance]');
  if (attForm) {
    var update = function () {
      ['present', 'absent', 'late', 'excused'].forEach(function (s) {
        var n = attForm.querySelectorAll('input[value="' + s + '"]:checked').length;
        var el = document.querySelector('[data-count="' + s + '"]');
        if (el) el.textContent = n;
      });
    };
    attForm.addEventListener('change', update);

    // On a register that was already saved, a changed status needs a reason.
    var reasonBox = attForm.querySelector('[data-att-reason]');
    var changedStatus = function () {
      return Array.prototype.some.call(attForm.querySelectorAll('.seg input[type=radio]'), function (r) {
        return r.defaultChecked && !r.checked;
      });
    };
    if (reasonBox) {
      var reasonInput = reasonBox.querySelector('input');
      attForm.addEventListener('change', function () {
        reasonBox.classList.toggle('needed', changedStatus());
      });
      reasonInput.addEventListener('input', function () { reasonBox.classList.remove('missing'); });
      attForm.addEventListener('submit', function (e) {
        if (changedStatus() && !reasonInput.value.trim()) {
          e.preventDefault();
          reasonBox.classList.add('needed', 'missing');
          reasonInput.focus();
          reasonBox.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      });
    }
    var all = document.querySelector('[data-mark-all]');
    if (all) all.addEventListener('click', function (e) {
      e.preventDefault();
      attForm.querySelectorAll('input[value="present"]').forEach(function (r) { r.checked = true; });
      update();
    });
    update();
  }

  // Photo upload tiles: show a preview of the chosen photo
  document.querySelectorAll('.upload input[type=file]').forEach(function (input) {
    input.addEventListener('change', function () {
      var tile = input.closest('.upload');
      var file = input.files && input.files[0];
      if (!file || !tile) return;
      var preview = tile.querySelector('.preview');
      if (preview && file.type.indexOf('image') === 0) {
        preview.style.backgroundImage = 'url(' + URL.createObjectURL(file) + ')';
      }
      tile.classList.add('has-file');
    });
  });

  // Ghana Card number: upper-case and add the dashes while typing
  var card = document.querySelector('[data-ghana-card]');
  if (card) card.addEventListener('input', function () {
    var digits = card.value.toUpperCase().replace(/^GHA/, '').replace(/\D/g, '').slice(0, 10);
    var out = 'GHA-' + digits.slice(0, 9);
    if (digits.length > 9) out += '-' + digits.slice(9);
    card.value = digits.length ? out : '';
  });

  // Class form: show the name ScAdmin will use (JHS 1A) while the level, year and stream are picked
  var classLevel = document.querySelector('[data-class-part="level"]');
  if (classLevel) {
    var LEVELS = { creche: ['Creche', 1], nursery: ['Nursery', 2], kg: ['KG', 2], primary: ['Basic', 6], jhs: ['JHS', 3] };
    var part = function (n) { return document.querySelector('[data-class-part="' + n + '"]'); };
    var showName = function () {
      var lv = LEVELS[classLevel.value], year = part('grade_level'), stream = part('stream'), name = part('name');
      if (!lv || !name) return;
      year.max = lv[1];
      var s = (stream.value || '').trim().toUpperCase();
      name.placeholder = lv[1] === 1 ? (lv[0] + ' ' + s).trim() : lv[0] + ' ' + (year.value || '1') + s;
    };
    ['level', 'grade_level', 'stream'].forEach(function (n) {
      var el = part(n); if (el) { el.addEventListener('input', showName); el.addEventListener('change', showName); }
    });
    showName();
  }

  // Auto-submit selects marked data-autosubmit
  document.querySelectorAll('[data-autosubmit]').forEach(function (el) {
    el.addEventListener('change', function () { el.form && el.form.submit(); });
  });

  // Confirm dangerous buttons
  document.querySelectorAll('[data-confirm]').forEach(function (el) {
    var evt = el.tagName === 'FORM' ? 'submit' : 'click';
    el.addEventListener(evt, function (e) {
      if (!window.confirm(el.getAttribute('data-confirm'))) e.preventDefault();
    });
  });
});

// ── Sign-up: live check of the school web address, and term/year price switch ──
(function () {
  var input = document.querySelector('[data-slug]');
  var status = document.getElementById('slug-status');
  var summary = document.getElementById('summary-slug');
  if (input && status) {
    var timer;
    input.addEventListener('input', function () {
      input.value = input.value.toLowerCase().replace(/[^a-z0-9-]/g, '');
      if (summary) summary.textContent = input.value || 'yourschool';
      clearTimeout(timer);
      if (input.value.length < 3) { status.textContent = 'At least 3 characters.'; status.className = 'help'; return; }
      timer = setTimeout(function () {
        fetch(status.dataset.checkUrl + '?slug=' + encodeURIComponent(input.value))
          .then(function (r) { return r.json(); })
          .then(function (d) {
            status.textContent = d.ok ? '✓ ' + d.address + ' is available' : d.message;
            status.className = 'help ' + (d.ok ? 'ok' : 'bad');
          }).catch(function () {});
      }, 350);
    });
    var name = document.getElementById('id_name');
    if (name && !input.value) {
      name.addEventListener('input', function () {
        if (input.dataset.touched) return;
        input.value = name.value.toLowerCase().replace(/\b(school|academy|international|the)\b/g, '')
          .replace(/[^a-z0-9]/g, '').slice(0, 30);
        input.dispatchEvent(new Event('input'));
      });
      input.addEventListener('keydown', function () { input.dataset.touched = '1'; });
    }
  }
  document.querySelectorAll('.cycle-switch input').forEach(function (r) {
    r.addEventListener('change', function () {
      var grid = document.querySelector('.plan-grid');
      if (grid) grid.dataset.cycle = r.value;
      document.querySelectorAll('.cycle-switch label').forEach(function (l) { l.classList.toggle('active', l.contains(r) && r.checked); });
    });
  });
}());
