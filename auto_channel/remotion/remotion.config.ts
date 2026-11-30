import { Config } from "@remotion/cli/config";

// "angle" = renderer GL estavel pro Chromium headless no Windows.
Config.setChromiumOpenGlRenderer("angle");
Config.setOverwriteOutput(true);
