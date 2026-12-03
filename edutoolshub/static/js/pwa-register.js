if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    const notice = document.getElementById("pwa-update-notice");
    const message = document.getElementById("pwa-update-message");
    const accept = document.getElementById("pwa-update-accept");
    const dismiss = document.getElementById("pwa-update-dismiss");
    let waitingWorker = null;
    let reloadAfterActivation = false;

    const announce = (text, hasUpdate = false) => {
      if (!notice || !message) return;
      message.textContent = text;
      notice.hidden = false;
      if (accept) accept.hidden = !hasUpdate;
    };

    if (dismiss) dismiss.addEventListener("click", () => {
      if (notice) notice.hidden = true;
    });

    if (accept) accept.addEventListener("click", () => {
      if (!waitingWorker) return;
      accept.disabled = true;
      reloadAfterActivation = true;
      announce("Updating EduToolsHub. This page will reload when the update is ready.");
      waitingWorker.postMessage({ type: "SKIP_WAITING" });
    });

    navigator.serviceWorker.addEventListener("controllerchange", () => {
      if (reloadAfterActivation) window.location.reload();
    });

    navigator.serviceWorker.register("/service-worker.js", { scope: "/" })
      .then((registration) => {
        const offerUpdate = (worker) => {
          waitingWorker = worker;
          announce("An EduToolsHub update is ready. Update now to load the latest version.", true);
        };

        if (registration.waiting && navigator.serviceWorker.controller) {
          offerUpdate(registration.waiting);
        }

        registration.addEventListener("updatefound", () => {
          const installing = registration.installing;
          if (!installing) return;
          installing.addEventListener("statechange", () => {
            if (installing.state === "installed") {
              if (navigator.serviceWorker.controller) offerUpdate(installing);
            } else if (installing.state === "redundant") {
              announce("The offline update could not be installed. EduToolsHub is still available; try again when your connection is stable.");
            }
          });
        });
      })
      .catch(() => {
        announce("Offline support could not be started. EduToolsHub remains available online; reload later to try again.");
      });
  });
}
