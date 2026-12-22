// =============================================================================
// geom.js — `leader_geom.cjs` の幾何ユーティリティを ES モジュールへ橋渡し
// =============================================================================

// `leader_geom.cjs` (classic `<script>`) が生やす global `LeaderGeom` を ES モジュールへ橋渡し
// する。ここでは取り込みと再エクスポートだけを行う。
const { parsePath, buildPath, parseTranslate, normColor, clampPointToBox } = window.LeaderGeom;

export { parsePath, buildPath, parseTranslate, normColor, clampPointToBox };
