import React from "react";
import ReactDOM from "react-dom/client";
import { PlatformApp } from "./PlatformApp";
import "./styles.css";
import "../../app/web/ui/platform.css";
import "../../app/web/ui/dashboard.css";
import "../../app/web/ui/repositories.css";
import "./search-controls.css";
import "./api.css";

try {
  document.documentElement.dataset.theme = localStorage.getItem("frog-theme") === "dark" ? "dark" : "light";
} catch {
  document.documentElement.dataset.theme = "light";
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <PlatformApp />
  </React.StrictMode>,
);
