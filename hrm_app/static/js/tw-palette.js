/* Palet aplikasi: kelas Tailwind blue/indigo/sky dipetakan ke skala hijau dan
   slate ke abu netral, agar halaman lama ikut palet tanpa menulis ulang kelasnya. */
(function () {
  if (!window.tailwind) return;
  const green = {
    50: "#ecfdf5", 100: "#d1fae5", 200: "#a7f3d0", 300: "#6ee7b7", 400: "#34d399",
    500: "#10b981", 600: "#0e9f6e", 700: "#0b8a5f", 800: "#0b6b4b", 900: "#064e3b", 950: "#022c22",
  };
  /* Abu netral (tanpa rona biru) menggantikan "slate" bawaan Tailwind */
  const neutral = {
    50: "#f7f7f7", 100: "#f0f0f0", 200: "#e4e4e4", 300: "#d0d0d0", 400: "#a3a3a3",
    500: "#737373", 600: "#555555", 700: "#404040", 800: "#2a2a2a", 900: "#1c1c1c", 950: "#111111",
  };
  window.tailwind.config = { theme: { extend: { colors: { blue: green, indigo: green, sky: green, slate: neutral } } } };
})();
