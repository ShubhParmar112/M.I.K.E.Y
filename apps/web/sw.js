// Push only. The message says an approval is waiting and nothing else: what the
// action is stays on the computer, and the page shows it once opened.

self.addEventListener("push", (event) => {
  event.waitUntil(
    self.registration.showNotification("Mikey", {
      body: "An approval is waiting for you.",
      tag: "approval", // one notification, replaced, however many cards arrive
      renotify: true,
      icon: "/app/icon.svg",
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    (async () => {
      const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      if (open.length) return open[0].focus();
      return self.clients.openWindow("/#approvals");
    })(),
  );
});
