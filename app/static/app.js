// Baris tabel yang bisa diklik: <tr class="row-link" data-href="...">.
// Tautan nama di dalam baris tetap menjadi jalur keyboard dan pembaca layar.
document.addEventListener("click", (event) => {
  const row = event.target.closest("tr[data-href]");
  if (!row || event.target.closest("a, button, input, select, textarea")) return;
  if (window.getSelection().toString()) return; // sedang memilih teks
  window.location.href = row.dataset.href;
});
