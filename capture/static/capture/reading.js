// While a document is being read, ask now and then whether it is done. Then show what was found,
// unless the person has started typing: never throw away what they typed.
const box = document.getElementById("reading");
let typing = false;
document.getElementById("entry").addEventListener("input", () => { typing = true; });

async function check() {
  let waiting = true;
  try {
    const reply = await fetch(box.dataset.url);
    if (reply.redirected) return;  // signed out
    waiting = !reply.ok || (await reply.json()).waiting;
  } catch { /* offline for a moment: ask again */ }
  if (waiting) return setTimeout(check, 2500);
  if (!typing) return location.replace(location.pathname);
  for (const line of box.children) line.hidden = !line.hidden;
}
setTimeout(check, 2500);
