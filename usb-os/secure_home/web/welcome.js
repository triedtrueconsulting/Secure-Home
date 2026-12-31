// What the Watch and Cameras pages show while there is no camera yet: how to start.

import { make } from "./watch.js";

/** The three steps to a working system, each with the button that leads there. */
export function welcome({ addCamera, connectPhone, testAlert, nas }) {
  const steps = [
    ["Add a camera", nas ? "Connect it to your router's Wi-Fi first, with the Tapo app. Then add it here. The next page shows every step." : "Charge it and put it beside this computer. Setting it up takes a few minutes.", "Add a camera", addCamera],
    ["Connect your phone", "Alerts and video in the Secure Home app on an Android phone.", nas ? "Open the alerts page" : "Connect a phone", connectPhone],
    ["Hear a test alert", "Make sure that an alert reaches this screen and your phone.", nas ? "Send a test alert" : "Go to test alert", testAlert],
  ];
  return make("section", { className: "welcome" },
    make("h1", { textContent: "Let's get your cameras watching" }),
    make("p", { textContent: "Three steps, in any order. You can come back to each one later on the System page." }),
    make("ol", {}, ...steps.map(([title, text, label, action], index) => {
      const button = make("button", { type: "button", className: index ? "quiet" : "", textContent: label });
      button.addEventListener("click", action);
      return make("li", {}, make("span", { className: "number", textContent: index + 1, ariaHidden: "true" }),
        make("h2", { textContent: title }), make("p", { textContent: text }), button);
    })));
}
