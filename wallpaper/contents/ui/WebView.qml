// The dashboard page. Kept in its own file so main.qml loads (and can explain the problem) even
// when the Qt WebEngine QML module isn't installed.

import QtQuick
import QtWebEngine

WebEngineView {
    id: view

    property string pageUrl
    signal pageLoaded(bool ok)

    // The page needs no input; leave clicks and the context menu to the desktop.
    enabled: false
    backgroundColor: "#04060a"
    url: pageUrl

    settings.showScrollBars: false
    settings.focusOnNavigationEnabled: false
    settings.javascriptCanOpenWindows: false
    settings.playbackRequiresUserGesture: true
    settings.pluginsEnabled: false
    settings.webGLEnabled: true
    settings.accelerated2dCanvasEnabled: true

    onLoadingChanged: function (info) {
        if (info.status === WebEngineView.LoadSucceededStatus) {
            view.pageLoaded(true);
        } else if (info.status === WebEngineView.LoadFailedStatus) {
            view.pageLoaded(false);
            retry.restart();
        }
    }
    onRenderProcessTerminated: function (status, exitCode) {
        view.pageLoaded(false);
        retry.restart();
    }

    Timer {
        id: retry
        interval: 3000
        onTriggered: view.url = view.pageUrl + "&retry=" + Date.now()
    }
}
