import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import "./workspace.css";
import { Popover } from "./windows/Popover";
import { VoiceOrb } from "./windows/VoiceOrb";
import { Confirm } from "./windows/Confirm";
import { Overlay } from "./windows/Overlay";
import { History } from "./windows/History";
import { Settings } from "./windows/Settings";

const hash = window.location.hash.replace("#", "").trim() || "popover";

function Root() {
  switch (hash) {
    case "orb":
      return <VoiceOrb />;
    case "confirm":
      return <Confirm />;
    case "overlay":
      return <Overlay />;
    case "history":
      return <History />;
    case "settings":
      return <Settings />;
    case "popover":
    default:
      return <Popover />;
  }
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>
);
