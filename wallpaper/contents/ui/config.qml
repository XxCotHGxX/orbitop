import QtQuick
import QtQuick.Controls as QQC2
import QtQuick.Layouts
import org.kde.kirigami as Kirigami

Kirigami.FormLayout {
    id: page

    property alias cfg_Url: url.text
    property alias cfg_TopInset: topInset.value
    property alias cfg_BottomInset: bottomInset.value
    property alias cfg_Fps: fps.value
    property alias cfg_Private: privacy.checked
    property int cfg_Gpu: 0
    property var gpuNames: []

    // Name the GPUs the running server found, so the choice isn't just a number.
    Component.onCompleted: {
        const base = (url.text || "http://127.0.0.1:47820/").replace(/\/?$/, "/");
        const xhr = new XMLHttpRequest();
        xhr.onreadystatechange = () => {
            if (xhr.readyState !== XMLHttpRequest.DONE || xhr.status !== 200) {
                return;
            }
            try {
                const gpus = JSON.parse(xhr.responseText).gpus || [];
                page.gpuNames = gpus.map((g, i) => (i === 0 ? g.name + " (default)" : g.name));
                gpu.currentIndex = Math.min(page.cfg_Gpu, Math.max(0, gpu.count - 1));
            } catch (e) {
            }
        };
        xhr.open("GET", base + "api/info");
        xhr.send();
    }

    QQC2.ComboBox {
        id: gpu
        Kirigami.FormData.label: "Graphics card:"
        Layout.preferredWidth: Kirigami.Units.gridUnit * 16
        model: page.gpuNames.length ? page.gpuNames : ["GPU " + page.cfg_Gpu + (page.cfg_Gpu === 0 ? " (default)" : "")]
        currentIndex: page.gpuNames.length ? page.cfg_Gpu : 0
        onActivated: index => {
            if (page.gpuNames.length) {
                page.cfg_Gpu = index;
            }
        }
    }

    QQC2.CheckBox {
        id: privacy
        Kirigami.FormData.label: "Screenshots:"
        text: "Hide the host name and IP addresses"
    }

    QQC2.SpinBox {
        id: topInset
        Kirigami.FormData.label: "Top margin (px):"
        from: 0
        to: 400
    }

    QQC2.SpinBox {
        id: bottomInset
        Kirigami.FormData.label: "Bottom margin (px):"
        from: 0
        to: 400
    }

    QQC2.SpinBox {
        id: fps
        Kirigami.FormData.label: "Frame rate cap:"
        from: 5
        to: 240
    }

    QQC2.TextField {
        id: url
        Kirigami.FormData.label: "Telemetry server:"
        placeholderText: "http://127.0.0.1:47820/"
        Layout.minimumWidth: Kirigami.Units.gridUnit * 16
    }

    QQC2.Label {
        Layout.maximumWidth: Kirigami.Units.gridUnit * 24
        wrapMode: Text.WordWrap
        opacity: 0.7
        text: "The wallpaper starts its own telemetry server on this computer when nothing answers at that address. "
            + "Lower the frame rate to save power; the graphs move at a fraction of it anyway. "
            + "The same dashboard opens in any browser at the address above."
    }
}
