# KDE HDR Display Correction

A guided calibration tool for an external HDR monitor on KDE Plasma Wayland. It measures the display, builds an HDR ICC profile, and lets KWin apply the correction to the whole desktop. The app can close after installation.

## Install the Flatpak

Get the x86-64 Flatpak from [GitHub Releases](https://github.com/dikelps/kde-hdr-display-correction/releases). Open it in Discover, or install the downloaded file in a terminal.

```sh
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak install --user --bundle kde-hdr-display-correction-x86_64.flatpak
```

The app installer is on GitHub. Flathub supplies the KDE runtime and, if you need it, DisplayCAL.

The app uses an installed copy of ArgyllCMS `spotread`. Install [DisplayCAL](https://flathub.org/apps/net.displaycal.DisplayCAL) for its meter driver, or use your distribution's ArgyllCMS with the instrument's USB permissions configured.

```sh
flatpak install --user flathub net.displaycal.DisplayCAL
```

The Flatpak uses `flatpak-spawn --host` to call the host’s KDE display utilities and the installed meter driver. This permission allows host execution as your user. The package reads KWin’s output configuration and DisplayCAL’s Argyll data directory. ArgyllCMS and spectral samples are external to the installer.

## Calibrate

1. Select the external HDR display, the colorimeter, and a CCSS or CCMX correction suited to the display and meter. Mount the meter at the center with its diffuser swung away from the lens. Pause Night Light.
2. Set your comfortable SDR brightness, then **Measure SDR white**. Choose **Enable HDR** to have the app switch the selected output and check its measurement profile.
3. Use the monitor’s own menu to choose a bright HDR mode. The app shows live brightness and RGB balance as you adjust the monitor toward D65 with the test patch on screen. If the monitor locks those controls in HDR, use the mode it exposes and continue when white is stable.

Follow the remaining prompts to generate the profile.

## Build

```sh
flatpak install --user flathub org.kde.Sdk//6.10 org.kde.Platform//6.10
bash packaging/build-flatpak.sh
```

The build writes the Flatpak installer to `dist/`.
