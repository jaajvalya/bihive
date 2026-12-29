import { useEffect, useRef } from "react";
import { useBlocker } from "react-router-dom";

import { Dialog } from "../ui/ui";

/** Asks before unsaved work is lost, both inside the app and when the tab closes. */
export function useLeaveGuard(dirty: boolean) {
  const free = useRef(false);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => dirty && !free.current && currentLocation.pathname !== nextLocation.pathname);
  useEffect(() => {
    if (!dirty) return;
    const ask = (event: BeforeUnloadEvent) => {
      if (!free.current) event.preventDefault();
    };
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [dirty]);
  return {
    release: () => {
      free.current = true;
    },
    dialog: blocker.state === "blocked" ? (
      <Dialog title="Leave without saving?" onClose={() => blocker.reset()} foot={<>
        <button type="button" className="btn" onClick={() => blocker.reset()}>Stay here</button>
        <button type="button" className="btn danger" onClick={() => blocker.proceed()}>Leave without saving</button>
      </>}>
        <p>Your changes on this page are not saved.</p>
      </Dialog>
    ) : null,
  };
}
