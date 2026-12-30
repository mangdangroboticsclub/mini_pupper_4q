/* UNO Q extensions to the Svelte app, bundled into m.js by Vite.
 * Order matters: camera_ui.js sets window.mpxUI (and window.mpxCamera), which
 * voice_ui.js and qwiic_ui.js read at startup; home_ui.js uses both mpxCamera and mpxVoice.
 */
import "./camera_ui.js";
import "./voice_ui.js";
import "./home_ui.js";
import "./skills_ui.js";
import "./qwiic_ui.js";
