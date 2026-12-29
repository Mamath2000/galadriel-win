import { createRoot } from "react-dom/client";
import { AuthGate } from "../auth/AuthProvider";
import { watchSession } from "../auth/http";
import { ownFieldErrors } from "../fieldErrors";
import { Console } from "./Console";
import { Setup } from "./Setup";
import "../theme.css";
import "./console.css";

watchSession();
ownFieldErrors();

createRoot(document.getElementById("root")!).render(
  <AuthGate badge="Console" setup={(done) => <Setup onDone={done} />}>
    <Console />
  </AuthGate>,
);
