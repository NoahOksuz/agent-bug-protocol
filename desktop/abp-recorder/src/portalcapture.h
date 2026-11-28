#pragma once
// Screen capture on Wayland: xdg-desktop-portal ScreenCast (over QDBus) -> PipeWire (via KPipeWire).
#include <QImage>
#include <QObject>
#include <QVariantMap>
#include <functional>
#include <memory>

class PipeWireSourceStream;
struct PipeWireFrame;

class PortalCapture : public QObject
{
    Q_OBJECT
public:
    explicit PortalCapture(QObject *parent = nullptr);
    ~PortalCapture() override;

    void start();           // may show the KDE permission dialog (first run only, thanks to restore_token)
    void probe();           // CreateSession only (never shows UI), then close: checks portal plumbing
    void stop();
    void setActive(bool active);
    bool isRunning() const { return m_stream != nullptr; }

Q_SIGNALS:
    void started();
    void failed(const QString &reason);
    void stopped();
    void frame(const QImage &image); // already downscaled to <= 1280 px wide, throttled to ~3 fps

private Q_SLOTS:
    void onResponse(uint response, const QVariantMap &results);
    void onSessionClosed();

private:
    using Handler = std::function<void(const QVariantMap &)>;
    void request(const QString &method, const QVariantList &args, QVariantMap options, Handler onOk);
    void selectSources();
    void startCast();
    void openRemote(uint nodeId);
    void onFrame(const PipeWireFrame &f);
    void fail(const QString &reason);

    QString m_session;
    QString m_pendingPath;
    Handler m_pending;
    std::unique_ptr<PipeWireSourceStream> m_stream;
    qint64 m_lastFrameMs = 0;
    bool m_warnedDmaBuf = false;
    int m_tokenCounter = 0;
};
