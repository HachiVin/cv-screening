// Baris tabel yang bisa diklik: <tr class="row-link" data-href="...">.
// Tautan nama di dalam baris tetap menjadi jalur keyboard dan pembaca layar.
document.addEventListener("click", (event) => {
  const row = event.target.closest("tr[data-href]");
  if (!row || event.target.closest("a, button, input, select, textarea")) return;
  if (window.getSelection().toString()) return; // sedang memilih teks
  window.location.href = row.dataset.href;
});

// Form keputusan HR: "Kategori baru" hanya tampil untuk "Ubah kategori".
const decision = document.getElementById("keputusan-pilih");
const newCategory = document.getElementById("kategori-baru-wrap");
if (decision && newCategory) {
  const sync = () => { newCategory.hidden = decision.value !== "ubah_kategori"; };
  decision.addEventListener("change", sync);
  sync();
}
