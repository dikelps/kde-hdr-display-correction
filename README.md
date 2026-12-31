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
3. Use the monitor’s own menu to choose a bright HDR mode. The app shows live brightness and RGB balance as you adjust the monitor toward D65 with a 480-logical-pixel test patch. If the monitor locks those controls in HDR, use the mode it exposes and continue when white is stable. Move the app window if the patch covers the controls.
4. Keep the automatic targets to use the measured SDR white and available D65 peak, or enter physical nits. The peak setting caps the measured range. The profile uses a fixed 1,600-nit PQ source endpoint for its highlight roll-off.
5. Start the calibration and keep the meter in place. The app measures the display, builds the 3D LUT, and verifies paper white and peak. Choose **Keep profile** to save the result or **Restore previous settings** to discard the preview.

The setup page offers **Use saved HDR**, **Return to SDR**, and **Restore original** for a measured display. Manual changes made in the monitor’s own menu remain your responsibility when switching modes. In a stopped or interrupted session, **Recover previous settings** restores the saved KDE configuration for that output.

## Supported setup

The reference setup is KDE Plasma 6.8.4 on Wayland with an external Dell S3221QS and an i1Display3. The host needs `kscreen-doctor`, HDR ICC selection, and a compositor that accepts HDR test patches. The measurement sweep was designed for a display that plateaus within the 400-nit PQ drive sweep. Other monitors and instruments may need different settings.

Keep each calibration with its display and physical HDR preset. The flatpak stores private readings, profiles and diagnostic reports in its application data folder. The wizard shows the measured paper white and HDR peak. It keeps the longer report with the run.

## Native install and CLI

Run `./install.sh` from a permanent checkout. It builds the Wayland patch client and installs the **KDE HDR Display Correction** launcher. It uses Python 3.11 or later, a C compiler, wayland-scanner and Wayland client headers, Little CMS 2, and the same host KDE and meter tools.

```sh
./hdr-calibration devices
./hdr-calibration calibrate --output DP-2 --meter-port 1 --meter-backend displaycal --correction /path/to/display.ccss
./hdr-calibration apply --output DP-2
./hdr-calibration sdr --output DP-2
./hdr-calibration verify --output DP-2
./hdr-calibration restore --output DP-2
./hdr-calibration recover
```

The Flatpak accepts the same arguments after `flatpak run io.github.dikelps.KdeHdrDisplayCorrection`. Optional native `--ddc` automates the tested S3221QS 100/100 sequence. The guided workflow asks users to make physical monitor adjustments.

Run the tests without changing the display using `.venv/bin/python -m unittest -v`. Set `HDR_REPLAY` to a finished run directory to reproduce its 3D LUT from the saved readings.

## Build the release installer

The build host needs Flatpak and the GdkPixbuf SVG loader for the app icon. On Ubuntu and Debian the loader comes from `librsvg2-common`.

```sh
flatpak install --user flathub org.kde.Sdk//6.10 org.kde.Platform//6.10
bash packaging/build-flatpak.sh
```

The script verifies pinned PyPI wheel checksums, compiles the patch client in the SDK, and writes the bundle to `dist/`. GitHub Actions can run the same build.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE). The HDR tone and gamut mapping code is adapted from [ICC Display Correction](https://github.com/dikelps/icc-display-correction/tree/30d68bd97b1b00d183cd3a6fb628f030c82f17e1/Calibration/hdr_calibration). Wayland protocol definitions retain their upstream license notices.
