// Notifications contain no deep links, account identifiers or event payloads.
self.addEventListener("notificationclick", event => {
  if (event.notification.tag !== "fd-paper-inbox") return;
  event.notification.close();
  event.waitUntil((async () => {
    const url = new URL("/messages", self.location.origin).href;
    const windows = await self.clients.matchAll({ type: "window" });
    const inbox = windows.find(client => client.url === url);
    if (inbox) return inbox.focus();
    // Leave any open ticket undisturbed.
    return self.clients.openWindow(url);
  })());
});
