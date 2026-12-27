try {
  if (localStorage.getItem('drmomenul_theme') === 'dark') {
    document.documentElement.classList.add('dark');
    document.documentElement.setAttribute('data-theme', 'dark');
  }
} catch (_e) {
  // Ignore storage restrictions (e.g., strict private browsing)
}
