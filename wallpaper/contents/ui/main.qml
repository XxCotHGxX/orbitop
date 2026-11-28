/*
 * Orbitop wallpaper: a live system monitor as the desktop background.
 *
 * It shows the Orbitop dashboard, which a small telemetry server (shipped inside this package,
 * contents/server/orbitop.py) serves on localhost. When nothing answers at the configured
 * address, the wallpaper starts that server itself; the server stops on its own once no
 * wallpaper or browser has been watching for a while.
 */

import QtQuick
import org.kde.plasma.plasmoid
import org.kde.plasma.plasma5support as P5Support

WallpaperItem {
    id: root

    readonly property string serverUrl: {
        const url = String(configuration.Url || "http://127.0.0.1:47820/").trim();
        return url.endsWith("/") ? url : url + "/";
    }
    // Only a server on this machine is ours to start.
    readonly property var localServer: /^http:\/\/(?:127\.0\.0\.1|localhost):(\d{1,5})\/$/.exec(serverUrl)
    readonly property string pageUrl: serverUrl + "?mode=wallpaper"
        + "&top=" + configuration.TopInset
        + "&bottom=" + configuration.BottomInset
        + "&fps=" + configuration.Fps
        + "&gpu=" + configuration.Gpu
        + (configuration.Private ? "&private=1" : "")

    property bool serverUp: false
    property bool everUp: false
    property bool loaded: false
    property string problem: ""
    property real lastStart: 0
    property int stale: 0

    Rectangle {
        anchors.fill: parent
        color: "#04060a"
    }

    Text {
        anchors.centerIn: parent
        width: parent.width * 0.8
        horizontalAlignment: Text.AlignHCenter
        wrapMode: Text.WordWrap
        visible: !root.loaded
        text: "ORBITOP  ·  " + (root.problem
            || (root.serverUp ? "loading the dashboard…" : "waiting for telemetry at " + root.serverUrl))
        color: "#6b7589"
        font.family: "monospace"
        font.pixelSize: 13
        font.letterSpacing: 1.5
    }

    // Qt WebEngine is loaded on demand, so a missing module becomes a message instead of a blank screen.
    Loader {
        id: web
        anchors.fill: parent
        active: root.everUp
        source: "WebView.qml"
        opacity: root.loaded ? 1 : 0
        Behavior on opacity {
            NumberAnimation { duration: 1200; easing.type: Easing.OutCubic }
        }
        onLoaded: {
            item.pageUrl = Qt.binding(() => root.pageUrl);
            item.pageLoaded.connect(ok => root.loaded = ok);
        }
        onStatusChanged: {
            if (status === Loader.Error) {
                root.problem = "Qt WebEngine for QML is missing. Install it (Arch: qt6-webengine · Debian/Ubuntu: "
                    + "qml6-module-qtwebengine · Fedora: qt6-qtwebengine · openSUSE: qt6-webengine-imports), then log out and in.";
            }
        }
    }

    P5Support.DataSource {
        id: shell
        engine: "executable"
        onNewData: (source, data) => {
            disconnectSource(source);
            if (data["exit code"] === 127) {
                root.problem = "Python 3 is needed to collect the readings. Install python3, then log out and in.";
            }
        }
    }

    function shellQuote(text) {
        return "'" + text.replace(/'/g, "'\\''") + "'";
    }

    function startServer() {
        if (!root.localServer || Date.now() - root.lastStart < 10000) {
            return;
        }
        root.lastStart = Date.now();
        const port = root.localServer[1];
        const script = decodeURIComponent(Qt.resolvedUrl("../server/orbitop.py").toString().replace(/^file:\/\//, ""));
        const log = "\"${XDG_RUNTIME_DIR:-/tmp}/orbitop-" + port + ".log\"";
        // setsid: the server outlives this command; a second screen's copy just finds the port taken.
        shell.connectSource("command -v python3 >/dev/null 2>&1 || exit 127; setsid -f python3 "
            + shellQuote(script) + " --port " + port + " --managed </dev/null >" + log + " 2>&1");
    }

    function check() {
        const xhr = new XMLHttpRequest();
        xhr.onreadystatechange = () => {
            if (xhr.readyState !== XMLHttpRequest.DONE) {
                return;
            }
            root.serverUp = xhr.status === 200;
            if (root.serverUp) {
                root.everUp = true;
                checkPage();
            } else {
                startServer();
            }
        };
        xhr.open("GET", root.serverUrl + "api/info");
        xhr.send();
    }

    // The server answering isn't enough: make sure the page is actually running and connected,
    // and reload it if it has been stuck for two checks in a row.
    function checkPage() {
        const view = web.item;
        if (!view || !root.loaded) {
            return;
        }
        view.runJavaScript("!!(window.orbitop && window.orbitop.state.info)", alive => {
            root.stale = alive ? 0 : root.stale + 1;
            if (root.stale >= 2) {
                root.stale = 0;
                view.reload();
            }
        });
    }

    // Quick checks until the server answers, then a calmer heartbeat that restarts it if it ever stops
    // (after an upgrade it exits on purpose, so the new version takes over within a few seconds).
    // Once loaded, the page reconnects to the stream by itself.
    Timer {
        interval: root.serverUp ? 5000 : 1500
        running: true
        repeat: true
        triggeredOnStart: true
        onTriggered: root.check()
    }
}
