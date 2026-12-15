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
