// Line-item table helpers: add/remove rows and live arithmetic hints.
// Only a convenience for the user - the server re-checks everything on save and on submit.
(function () {
  var table = document.getElementById('lines');
  var body = table.tBodies[0];
  var calcOut = document.getElementById('calc-total');
  var FIELDS = ['sku', 'description', 'quantity', 'unit_price', 'line_total'];

  function toPaise(text) {
    var s = String(text || '').replace(/₹|rs\.?|inr|,|\s/gi, '');
    if (!/^\d+(\.\d+)?$/.test(s)) return null;
    var parts = s.split('.');
    return parseInt(parts[0], 10) * 100 + parseInt(((parts[1] || '') + '00').slice(0, 2), 10);
  }
  function show(paise) {
    var r = Math.floor(paise / 100), p = String(paise % 100).padStart(2, '0');
    return '₹' + r.toLocaleString('en-IN') + '.' + p;
  }
  function input(row, field) { return row.querySelector('input[name$="-' + field + '"]'); }

  function renumber() {
    Array.prototype.forEach.call(body.rows, function (row, i) {
      row.cells[0].textContent = i + 1;
      FIELDS.forEach(function (f) { var el = input(row, f); if (el) el.name = 'line-' + (i + 1) + '-' + f; });
    });
  }

  function recalc() {
    var sum = 0, complete = body.rows.length > 0;
    Array.prototype.forEach.call(body.rows, function (row) {
      var qty = parseFloat(String(input(row, 'quantity').value).replace(/,/g, ''));
      var price = toPaise(input(row, 'unit_price').value);
      var total = toPaise(input(row, 'line_total').value);
      var hint = row.querySelector('.hint');
      hint.textContent = '';
      if (!isNaN(qty) && price !== null) {
        var expected = Math.round(qty * price);
        if (total === null || Math.abs(expected - total) > 100) hint.textContent = 'qty × price = ' + show(expected);
      }
      if (total === null) complete = false; else sum += total;
    });
    calcOut.textContent = complete ? show(sum) : '—';
  }

  document.getElementById('add-line').addEventListener('click', function () {
    var row = body.insertRow();
    row.innerHTML = '<td class="muted"></td>' +
      '<td><input class="sku"></td><td><input></td>' +
      '<td><input class="num" inputmode="decimal"></td><td><input class="num" inputmode="decimal"></td>' +
      '<td><input class="num" inputmode="decimal"><small class="hint"></small></td>' +
      '<td><button type="button" class="link remove" title="Remove line">✕</button></td>';
    var inputs = row.querySelectorAll('input');
    FIELDS.forEach(function (f, i) { inputs[i].name = 'line-0-' + f; });
    renumber();
    inputs[0].focus();
  });

  body.addEventListener('click', function (e) {
    if (e.target.classList.contains('remove')) { e.target.closest('tr').remove(); renumber(); recalc(); }
  });
  table.addEventListener('input', function (e) { e.target.classList.remove('bad'); recalc(); });
  recalc();
})();
