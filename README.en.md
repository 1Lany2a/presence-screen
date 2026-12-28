# Presence Screen

[简体中文](README.md) · [Windows installer](https://github.com/1Lany2a/presence-screen/releases/download/v1.2.0/PresenceScreen-1.2.0-setup.exe) · [Portable ZIP](https://github.com/1Lany2a/presence-screen/releases/download/v1.2.0/PresenceScreen-1.2.0-portable-win64.zip) · [Releases](https://github.com/1Lany2a/presence-screen/releases)

Presence Screen helps keep messages and documents out of view when you leave your desk or look down at your phone. It uses your webcam to detect faces locally. Looking down can trigger protection if your face drops out of the detection area. Moving your eyes alone won't trigger it.

**Press any key or move the mouse to restore the screen.** This works even with owner recognition enabled. Anyone at your keyboard can do it, so use **Win + L** when you need to lock Windows.

![Light theme showing protection modes, timers and face range](assets/screenshots/settings-en.png)

## Get started

1. On Windows 10 or 11 x64, run the installer or extract the portable ZIP and launch `PresenceScreen.exe`. Allow camera access and connect to the internet for the initial model download.
2. Open **Camera**. Sit normally and adjust **Face range**. The yellow circle shows the detection area. Green boxes count toward presence. Orange boxes indicate turned or out-of-range faces. Drag the preview to move it.
3. Select **Blur**, set **Away delay** to 10 seconds and wait for startup to finish. Stop using the keyboard and mouse, then look down or step away. The timer starts after **Input guard** expires if no qualifying face remains.
4. Choose **To tray** to keep protection running. Settings save automatically. **Pause** suspends protection. **Quit** releases the camera.

The app reads the Windows display language at startup. Chinese locales use Simplified Chinese. All other locales use English. Quit from the tray and reopen after changing languages.

## Choose a mode

| Mode | When it activates |
| --- | --- |
| Screen off | Turns off the display after the away delay. |
| Blur | Blurs and dims the screen after the away delay. |
| Distance blur | Increases blur as you move farther away. Losing sight of your face in a usable picture gradually brings the blur to its strongest level. |

For **Distance blur**, sit at your usual distance, face the camera and select **Calibrate**. Click **Preview** to watch the level change for up to 60 seconds while the screen stays clear. Click **Stop** to resume protection early. Distance is estimated from face width. Turning your head can affect the estimate. Recalibrate after moving the camera.

![Distance preview with level 3 selected](assets/screenshots/level-preview-en.png)

### If the camera is off or the room is too dark

Once the app confirms the problem, a banner at the top of the screen shows the reason and the idle threshold. **Screen off** and **Blur** use keyboard and mouse idle time alone. With a five-second input guard, protection can start after five idle seconds without adding the away delay. If the guard is off, the away delay supplies the threshold. Startup and wake grace periods still apply.

The **Distance blur** card becomes unavailable. If it was selected, the app temporarily uses blur and resumes distance detection when usable frames return. Existing protection stays in place. You can still restore the screen by keyboard or mouse.

## Face recognition and onlooker alerts

![Privacy controls for face restore, wake delay, alerts and enrollment](assets/screenshots/privacy-light-en.png)

Under **Privacy**, enable **Restore on face detection**. With only your face visible, click **Enroll face**, look at the camera and confirm that **Owner only** is on. Without enrollment, any qualifying face can restore the screen. Turn off face restore if you prefer manual recovery. **Wake delay** gives you time to work after recovery. **Onlooker alert** displays a banner when multiple faces are facing the screen.

Camera frames are processed locally. Enrollment stores a face feature vector, not a photo. Use **Delete** to remove it. Treat the data folder as private.

## Updates and local files

Quit the old version from the tray before upgrading. Run the new installer over the installed version. Its data lives in `%APPDATA%\presence-screen`. For portable upgrades, extract into a new folder, keep `portable.txt` next to the executable and transfer your old `data` folder locally.

## Run from source

The Windows build uses 64-bit Python 3.14, Tk and OpenCV. In PowerShell, from the project root, run

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe src\main.py --settings
```

Use `--preview` to check camera framing or `--dry-run` to log decisions without covering the screen. See the [default settings](src/presence_screen/config.py) and [model manifest](src/presence_screen/models.py) for offline setup. Place verified models in the data folder's `models` subfolder.

The code is [MIT licensed](LICENSE). [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) and [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) are downloaded separately under their respective licenses. Optional person detection requires separately supplied [Ultralytics YOLO](https://github.com/ultralytics/ultralytics) weights and compliance with their license.
