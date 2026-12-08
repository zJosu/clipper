/** Applied before first paint. Preserve the theme chosen before the rename to Clipper. */
export const THEME_STORAGE_KEY = "clipper-theme";
export const LOGO_STORAGE_KEY = "clipper-logo";
export const LEGACY_THEME_KEY = "clipstudio-theme";

export const PREFERENCES_SCRIPT = `(function(){try{
  var d=document.documentElement, k="${THEME_STORAGE_KEY}", old="${LEGACY_THEME_KEY}";
  var t=localStorage.getItem(k), previous=localStorage.getItem(old);
  if(previous!==null){if(t===null){t=previous;localStorage.setItem(k,t)}localStorage.removeItem(old)}
  if(t==="dark"){d.classList.remove("light");d.classList.add("dark")}
  else{d.classList.remove("dark");d.classList.add("light")}
  var logo=localStorage.getItem("${LOGO_STORAGE_KEY}");
  if(logo&&/^[a-d]$/.test(logo))d.setAttribute("data-logo",logo)
}catch(e){}})()`;
