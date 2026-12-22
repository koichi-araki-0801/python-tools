// =============================================================================
// book.js — 左の目次に、いま読んでいる見出しを示す (手引き・設計の HTML に埋め込む)
// =============================================================================
// 画面の上から 1/4 に入った見出しを「いま読んでいる所」とみなし、目次のリンクに `.now` を付ける。
(() => {
  const links = [...document.querySelectorAll('nav.toc a[href^="#"]')];
  const byId = new Map(links.map((a) => [a.getAttribute("href").slice(1), a]));
  const seen = new IntersectionObserver((entries) => {
    for (const e of entries) {
      const link = byId.get(e.target.id);
      if (!e.isIntersecting || !link) { continue; }
      links.forEach((x) => x.classList.remove("now"));
      link.classList.add("now");
    }
  }, { rootMargin: "0px 0px -75% 0px" });
  document.querySelectorAll("main h1[id], main h2[id], main h3[id], main h4[id], main section[id]")
    .forEach((el) => seen.observe(el));
})();
