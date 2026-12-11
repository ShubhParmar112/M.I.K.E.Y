// Sends the folder window in front to another folder, and prints its number once it is there.
// Arguments: the folder, then "number|title" of each folder window, front to back.
// Run by cscript, because PowerShell takes seconds to start.
var folder = WScript.Arguments(0);
var all = new ActiveXObject("Shell.Application").Windows();

function tabOf(id, title) {
  // A window can hold several tabs. Its title starts with the name of the one showing.
  var first = null;
  for (var i = 0; i < all.Count; i++) {
    var tab = all.Item(i);
    if (!tab || String(tab.HWND) !== id) continue;
    if (tab.LocationName && title.indexOf(tab.LocationName) === 0) return tab;
    first = first || tab;
  }
  return first;
}

for (var n = 1; n < WScript.Arguments.length; n++) {
  var line = WScript.Arguments(n), cut = line.indexOf("|"), id = line.substring(0, cut);
  var tab = tabOf(id, line.substring(cut + 1));
  if (!tab) continue;
  tab.Navigate2(folder);
  for (var tries = 0; tries < 60; tries++) {
    var now = "";
    try { now = tab.Document.Folder.Self.Path; } catch (e) { /* between two folders */ }
    if (now.toLowerCase() === folder.toLowerCase()) { WScript.Echo(id); break; }
    WScript.Sleep(50);
  }
  break;
}
