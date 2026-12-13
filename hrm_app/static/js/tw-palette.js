/* Palet UI Pangong: kelas Tailwind blue/indigo/sky dipetakan ke Sky Blue Pangong,
   dan slate ke cool grey netral agar seluruh halaman serasi dengan gaya referensi Pangong. */
(function () {
  if (!window.tailwind) return;
  const skyPangong = {
    50: "#f0f9ff",
    100: "#e0f2fe",
    200: "#bae6fd",
    300: "#7dd3fc",
    400: "#38bdf8",
    500: "#22a7f0",
    600: "#0ea5e9",
    700: "#0284c7",
    800: "#0369a1",
    900: "#0c4a6e",
    950: "#082f49",
  };
  const coolSlate = {
    50: "#f8fafc",
    100: "#f1f5f9",
    200: "#e6ebf1",
    300: "#cbd5e1",
    400: "#94a3b8",
    500: "#64748b",
    600: "#475569",
    700: "#334155",
    800: "#1e293b",
    900: "#0f172a",
    950: "#090d14",
  };
  window.tailwind.config = {
    theme: {
      extend: {
        colors: {
          blue: skyPangong,
          indigo: skyPangong,
          sky: skyPangong,
          slate: coolSlate,
        },
      },
    },
  };
})();
