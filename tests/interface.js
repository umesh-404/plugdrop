// Interface checks. Paste into the console of `python -m plugdrop --demo --no-window`, with window.DEST set
// to an empty folder. Returns the checks that failed.
await (async () => {
  const $ = (s, r = document) => r.querySelector(s), $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const until = async (test, ms = 8000) => { const t = performance.now(); while (performance.now() - t < ms) { if (test()) return true; await wait(30); } return false; };
  const failed = [], passed = [];
  const check = (name, ok, seen) => (ok ? passed : failed).push(ok ? name : `${name}: ${JSON.stringify(seen)}`);
  const nav = n => $$("#nav button").find(b => b.textContent.startsWith(n));
  const click = (el, o = {}) => el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, detail: 1, ...o }));
  const ids = () => $$(".tile.on").length, scroll = $("#scroll"), viewer = $("#viewer");
  const bar = () => $("#selection").hidden ? "" : $("#selection span").textContent;
  const escape = async () => { viewer.dispatchEvent(new Event("cancel", { cancelable: true })); await until(() => !viewer.open); };
  const album = n => $$(".album").find(a => $("b", a).textContent === n);
  if (viewer.open) await escape();

  // sorting
  nav("All photos").click(); await wait(400);
  const times = () => $$(".tile > button[data-n]").sort((a, b) => a.dataset.n - b.dataset.n).slice(0, 6).map(b => b.ariaLabel);
  const newest = times();
  const sort = v => { $("#sort").value = v; $("#sort").dispatchEvent(new Event("change")); };
  sort("old"); await wait(300);
  check("oldest first differs", times()[0] !== newest[0], times());
  const heads = $$(".grid h2").map(x => x.firstChild.data);
  check("headings unique", new Set(heads).size === heads.length, heads);
  sort("big"); await wait(300);
  check("largest first has no headings, videos first", !$(".grid h2") && $$(".tile > button[data-n]").find(b => b.dataset.n === "0").ariaLabel.startsWith("Video"));
  sort("new"); await wait(300);

  // dates
  const day = b => $(`#${b}`), type = (b, v) => { day(b).value = v; day(b).dispatchEvent(new Event("change")); };
  const total = () => parseInt($("#subtitle").textContent.match(/([\d,]+) photo/)?.[1].replace(",", "") || 0) + parseInt($("#subtitle").textContent.match(/([\d,]+) video/)?.[1] || 0);
  $("#dates").click(); await wait(300);
  check("the dates open next to their button", $("#when").matches(":popover-open") && Math.abs($("#when").getBoundingClientRect().top - $("#dates").getBoundingClientRect().bottom) < 14, $("#when").getBoundingClientRect());
  type("from", "2025-04-01"); type("to", "2025-05-15"); await wait(200);
  const some = total();
  check("only photos from these days", some > 10 && some < 30 && $$(".grid h2").every(x => /April|May/.test(x.textContent)), [some, $$(".grid h2").map(x => x.textContent)]);
  check("the button says so", $("#dates").classList.contains("on") && $("#dates").title.includes("2025") && $("#subtitle").textContent.includes("2025"), $("#dates").title);
  type("from", "2025-05-15"); type("to", "2025-04-01"); await wait(100);
  check("the wrong way round is understood", total() === some, total());
  type("from", ""); await wait(100);
  check("from the beginning", total() > 10 && $("#subtitle").textContent.startsWith("Until"), $("#subtitle").textContent);
  $$("#presets button").find(b => b.textContent === "Today").click(); await wait(100);
  check("no photos from today, and a way back", $(".empty button")?.textContent === "Show all dates" && day("from").value === day("to").value, $("#content").textContent);
  $$("#presets button").find(b => b.textContent === "Last year").click(); await wait(100);
  check("last year", day("from").value.endsWith("-01-01") && day("to").value.endsWith("-12-31") && $$("#presets [aria-pressed=true]").length === 1, [day("from").value, day("to").value]);
  type("to", "2025-05-15"); type("from", "2025-04-01"); $("#when").hidePopover();

  // names
  $("#actions .primary").click(); await wait(200);
  const names = $("#names"), choose = async v => { names.value = v; names.dispatchEvent(new Event("change")); await wait(350); return $("#example").textContent; };
  check("copies what is shown", $("#copy-title").textContent === `Copy ${some} items`, $("#copy-title").textContent);
  check("original names", /^For example IMG_\d+\.\w+$/.test(await choose("{name}")), $("#example").textContent);
  check("date and time", /^For example 2025-05-\d\d \d\d\.\d\d\.\d\d\.\w+$/.test(await choose("{date} {time}")), $("#example").textContent);
  await choose(""); $("#pattern").value = "Trip "; $("#pattern").setSelectionRange(5, 5);
  $$("#tokens button").find(b => b.textContent === "Year").click(); await wait(350);
  check("own pattern", $("#pattern").value === "Trip {year}" && /^For example Trip 2025\.\w+$/.test($("#example").textContent), [$("#pattern").value, $("#example").textContent]);
  await choose("{name}");
  check("the buttons stay in sight", $("#go").getBoundingClientRect().bottom <= innerHeight, $("#go").getBoundingClientRect().bottom);
  $("#cancel").click();
  nav("All photos").click(); await wait(400);
  check("another view starts with all dates", !$("#dates").classList.contains("on") && total() === 260, total());

  // selecting
  const pick = n => $(`.tile > button[data-n="${n}"]`).parentElement.querySelector(".pick");
  click(pick(8)); await wait(50);
  $("#search").value = "IMG_4250"; $("#search").dispatchEvent(new Event("input")); await wait(400);
  check("search clears selection and circles", !bar() && !$("#content").classList.contains("selecting"), bar());
  click($(".tile > button[data-n]"), { shiftKey: true }); await wait(50);
  check("shift-click after search selects one", bar().startsWith("1 item"), bar());
  $("#search").value = ""; $("#search").dispatchEvent(new Event("input")); await wait(400);
  click(pick(2)); click($(`.tile > button[data-n="5"]`), { shiftKey: true });
  check("shift range", ids() === 4 && pick(3).ariaPressed === "true", ids());
  nav("Albums").click(); await wait(400);
  check("albums start unselected", !$("#content").classList.contains("selecting"));
  const order = $$(".album b").map(b => b.textContent);
  click($(".pick", album(order[0]))); click($(".album > button", album(order[2])) || $("button", album(order[2])), { shiftKey: true });
  check("album range follows the screen", $$(".album.on b").map(b => b.textContent).join() === order.slice(0, 3).join(), $$(".album.on b").map(b => b.textContent));
  $("#selection button").click();

  // the Select button, dragging and Select all
  nav("All photos").click(); await wait(400);
  $("#select").click(); await wait(50);
  check("Select shows circles and a hint", $("#content").classList.contains("selecting") && !$("#selection").hidden && !ids());
  click($(`.tile > button[data-n="1"]`));
  check("a click selects while selecting", ids() === 1 && !viewer.open, ids());
  const middle = n => { const r = $(`.tile > button[data-n="${n}"]`).getBoundingClientRect(); return { bubbles: true, cancelable: true, pointerType: "mouse", button: 0, buttons: 1, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 }; };
  $(`.tile > button[data-n="3"]`).dispatchEvent(new PointerEvent("pointerdown", middle(3)));
  for (const n of [4, 7, 9, 6]) dispatchEvent(new PointerEvent("pointermove", middle(n)));
  dispatchEvent(new PointerEvent("pointerup", middle(6))); click($(`.tile > button[data-n="6"]`)); await wait(80);
  check("dragging selects a range and follows the pointer back", ids() === 5 && bar().startsWith("5 items"), [ids(), bar()]);
  $$("#selection button").find(b => b.textContent === "Select all").click();
  check("Select all", bar().startsWith("260 items"), bar());
  $("#select").click();
  check("Cancel clears the selection", !$("#content").classList.contains("selecting") && $("#selection").hidden);
  nav("Albums").click(); await wait(400);

  // double clicks
  click($("button", album("Family"))); await wait(60);
  click($(`.tile > button[data-n="0"]`), { detail: 2 }); await wait(100);
  check("double-clicking an album doesn't open a photo", !viewer.open && $("#title").textContent === "Family");
  nav("All photos").click(); await wait(300);
  click($(`.tile > button[data-n="4"]`)); await wait(40);
  $(".stage").dispatchEvent(new MouseEvent("dblclick", { bubbles: true, clientX: 500, clientY: 400 }));
  await until(() => !viewer.classList.contains("moving"));
  check("double-clicking a photo doesn't zoom", $(".frame").style.transform === "", $(".frame").style.transform);
  check("controls can be used", getComputedStyle($(".chrome button")).pointerEvents === "auto");
  const centre = el => { const r = el.getBoundingClientRect(); return Math.abs(r.x + r.width / 2 - $(".stage").clientWidth / 2); };
  check("the date is in the middle", centre($(".chrome header p")) < 2, centre($(".chrome header p")));
  check("the film strip marks the photo shown", $(".strip .here") && centre($(".strip .here")) < 2, $(".strip .here") && centre($(".strip .here")));
  $("[name=next]").focus(); $("[name=next]").click(); await wait(60);
  check("focus stays on Next", document.activeElement.name === "next", document.activeElement.name);
  await wait(700); await escape();
  check("closed cleanly", !$(".away") && !viewer.classList.contains("moving"));

  // keeping the place
  scroll.scrollTop = scroll.scrollHeight * .5; await wait(300);
  const first = () => Math.min(...$$(".tile").filter(t => t.getBoundingClientRect().bottom > 90).map(t => +$("[data-n]", t).dataset.n));
  const before = first(), zoom = $("#zoom"), was = zoom.value;
  zoom.value = +was + 40; zoom.dispatchEvent(new Event("input")); await wait(200);
  check("zooming keeps the place", Math.abs(first() - before) < 14, [before, first()]);
  zoom.value = was; zoom.dispatchEvent(new Event("input")); await wait(200);
  const inOrder = $$(".grid [data-n]").map(b => +b.dataset.n);
  scroll.scrollTop -= 900; await wait(300);
  const now = $$(".grid [data-n]").map(b => +b.dataset.n);
  check("tab order follows the screen", now.every((n, i) => !i || n > now[i - 1]), inOrder.length);

  // copying: one job per submit, Stop works while the panel updates, selection kept when it wasn't copied
  scroll.scrollTop = 0; await wait(300);
  if (!$('.tile > button[data-n="0"]')) {
    const t = performance.now(), ok = await until(() => $('.tile > button[data-n="0"]'), 4000);
    return { failed: ["first photo missing", $("#title").textContent, scroll.scrollTop, $(".grid")?.style.height, $$(".tile > button[data-n]").slice(0, 3).map(b => b.dataset.n), viewer.open, ok, performance.now() - t], passed: passed.length };
  }
  click(pick(0)); click(pick(1));
  $("#actions .primary").click(); await wait(300);
  $("#dest").value = window.DEST; $("#dest").dispatchEvent(new Event("input")); await wait(400);
  const form = $("#copy form"), jobs = $$(".job").length, submit = () => form.dispatchEvent(new Event("submit", { cancelable: true }));
  submit(); submit(); submit();
  await until(() => $$(".job").length > jobs); await wait(300);
  check("three submits, one job", $$(".job").length === jobs + 1, $$(".job").length - jobs);
  check("other selection kept", bar().startsWith("2 items"), bar());
  const stop = $$(".job .link").find(b => b.textContent === "Stop");
  if (stop) { await wait(600); check("Stop button survives updates", stop.isConnected || !$$(".job .link").some(b => b.textContent === "Stop")); }
  await until(() => !$$(".job .link").some(b => /Stop/.test(b.textContent)), 30000);
  check("finished", /copied|already there/.test($(".job").innerText), $(".job").innerText);
  const top = scroll.scrollTop;
  check("grid not disturbed", scroll.scrollTop === top && $("#title").textContent === "All photos");

  // files
  nav("On My iPhone").click(); await until(() => $$(".place").length > 3);
  const places = $$(".place").map(b => `${$("b", b).textContent} ${$("small", b).textContent}`);
  check("On My iPhone shows folders with their items, empty ones last", places.join() === "Sketchbook 1 item,VLC 2 items,Media folders Photos and videos,Paper Empty", places);
  const open = name => $$(".place > button:not(.pick)").find(b => $("b", b).textContent === name);
  open("VLC").click(); await until(() => $(".entries"));
  check("On My iPhone stays marked inside a folder", nav("On My iPhone").ariaCurrent === "page" && !$("#back").hidden);
  $("#back").click(); await until(() => open("VLC"));
  check("Back leads to On My iPhone", $("#title").textContent === "On My iPhone", $("#title").textContent);
  open("VLC").click(); await until(() => $(".entries"));
  $("#select").click(); click($$(".place > button:not(.pick)")[0]); click($$(".place > button:not(.pick)")[1]);
  check("files and folders can be selected as icons", bar().startsWith("2 items selected"), bar());
  $("#select").click();
  check("Cancel leaves selecting", $("#selection").hidden && $("#select").textContent === "Select");
  $("#actions .icon").click(); await until(() => $$(".row").length > 1);
  const box = $$(".row input")[1]; box.focus(); click(box); await wait(100);
  check("focus stays on the ticked row", document.activeElement === $$(".row input")[1], document.activeElement.tagName);
  $$("#selection button").find(b => b.textContent === "Clear").click(); $("#select").click(); click($(".row.dir button")); await wait(100);
  check("a folder in the list can be selected", $(".row.dir").classList.contains("on") && !$(".crumbs"), bar());
  $("#select").click();
  const folder = $(".row.dir button"), name = folder.textContent;
  click(folder); click(folder, { detail: 2 }); await wait(500);
  check("double-clicking a folder opens it once", $(".crumbs").textContent.endsWith(name), $(".crumbs").textContent);

  // storage
  nav("Storage").click(); await until(() => $$(".sizes .row").length > 1);
  const sized = $$(".sizes .row:not(.head) > :nth-child(2)").map(x => x.textContent);
  check("apps by size, tiny ones left out", sized.join() === "Mountain Racer,VLC,Sketchbook", sized);
  const shares = $$(".stack i").map(i => parseFloat(i.style.flexBasis));
  check("storage bar adds up", Math.abs(shares.reduce((n, s) => n + s, 0) - 46.15) < 0.1, shares);
  $(".sizes button").click(); await wait(400);
  check("an app that shares files opens from there", $("#title").textContent === "VLC", $("#title").textContent);
  return { failed, passed: passed.length };
})();
