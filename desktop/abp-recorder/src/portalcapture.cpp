#include "portalcapture.h"

#include <QCoreApplication>
#include <QDBusConnection>
#include <QDBusMessage>
#include <QDBusObjectPath>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <QDBusUnixFileDescriptor>
#include <QDBusArgument>
#include <QDateTime>
#include <QDebug>
#include <QSettings>

#include <fcntl.h>
#include <pipewiresourcestream.h>

namespace {
const QString kService = QStringLiteral("org.freedesktop.portal.Desktop");
const QString kPath = QStringLiteral("/org/freedesktop/portal/desktop");
const QString kIface = QStringLiteral("org.freedesktop.portal.ScreenCast");
constexpr int kMaxWidth = 1280;
constexpr int kMinFrameIntervalMs = 300; // ~3 fps

enum SourceType : uint { Monitor = 1, Window = 2 };
enum CursorMode : uint { Hidden = 1, Embedded = 2, Metadata = 4 };
}

PortalCapture::PortalCapture(QObject *parent) : QObject(parent) {}
PortalCapture::~PortalCapture() { stop(); }

void PortalCapture::request(const QString &method, const QVariantList &args, QVariantMap options, Handler onOk)
{
    auto bus = QDBusConnection::sessionBus();
    const QString token = QStringLiteral("abp%1_%2").arg(QCoreApplication::applicationPid()).arg(++m_tokenCounter);
    QString sender = bus.baseService().mid(1).replace(u'.', u'_');
    const QString reqPath = kPath + QStringLiteral("/request/") + sender + u'/' + token;
    options.insert(QStringLiteral("handle_token"), token);

    // Subscribe before calling to avoid racing the Response signal.
    if (!m_pendingPath.isEmpty())
        bus.disconnect(kService, m_pendingPath, QStringLiteral("org.freedesktop.portal.Request"), QStringLiteral("Response"),
                       this, SLOT(onResponse(uint, QVariantMap)));
    m_pendingPath = reqPath;
    m_pending = std::move(onOk);
    bus.connect(kService, reqPath, QStringLiteral("org.freedesktop.portal.Request"), QStringLiteral("Response"),
                this, SLOT(onResponse(uint, QVariantMap)));

    auto msg = QDBusMessage::createMethodCall(kService, kPath, kIface, method);
    QVariantList all = args;
    all << options;
    msg.setArguments(all);
    auto *w = new QDBusPendingCallWatcher(bus.asyncCall(msg), this);
    connect(w, &QDBusPendingCallWatcher::finished, this, [this, method](QDBusPendingCallWatcher *w) {
        w->deleteLater();
        QDBusPendingReply<QDBusObjectPath> r = *w;
        if (r.isError())
            fail(QStringLiteral("%1 failed: %2").arg(method, r.error().message()));
    });
}

void PortalCapture::onResponse(uint response, const QVariantMap &results)
{
    auto handler = std::exchange(m_pending, nullptr);
    if (response != 0) {
        fail(response == 1 ? QStringLiteral("Screen sharing was cancelled") : QStringLiteral("Portal request failed (%1)").arg(response));
        return;
    }
    if (handler) handler(results);
}

void PortalCapture::start()
{
    if (m_stream || !m_session.isEmpty()) return;
    static int s_sessions = 0;
    QVariantMap opts{{QStringLiteral("session_handle_token"),
                      QStringLiteral("abpsession%1_%2").arg(QCoreApplication::applicationPid()).arg(++s_sessions)}};
    request(QStringLiteral("CreateSession"), {}, opts, [this](const QVariantMap &res) {
        m_session = res.value(QStringLiteral("session_handle")).toString();
        if (m_session.isEmpty()) return fail(QStringLiteral("Portal returned no session"));
        QDBusConnection::sessionBus().connect(kService, m_session, QStringLiteral("org.freedesktop.portal.Session"),
                                              QStringLiteral("Closed"), this, SLOT(onSessionClosed()));
        selectSources();
    });
}

void PortalCapture::probe()
{
    QVariantMap opts{{QStringLiteral("session_handle_token"), QStringLiteral("abpprobe%1").arg(QCoreApplication::applicationPid())}};
    request(QStringLiteral("CreateSession"), {}, opts, [this](const QVariantMap &res) {
        m_session = res.value(QStringLiteral("session_handle")).toString();
        qInfo() << "Portal probe OK, session" << m_session;
        stop();
    });
}

void PortalCapture::selectSources()
{
    QVariantMap opts{
        {QStringLiteral("types"), uint(Monitor | Window)}, // user may pick a screen or one window
        {QStringLiteral("multiple"), false},
        {QStringLiteral("cursor_mode"), uint(Embedded)},
        {QStringLiteral("persist_mode"), uint(2)}, // persist until explicitly revoked
    };
    const QString token = QSettings().value(QStringLiteral("portal/restore_token")).toString();
    if (!token.isEmpty()) opts.insert(QStringLiteral("restore_token"), token);
    request(QStringLiteral("SelectSources"), {QVariant::fromValue(QDBusObjectPath(m_session))}, opts,
            [this](const QVariantMap &) { startCast(); });
}

void PortalCapture::startCast()
{
    request(QStringLiteral("Start"), {QVariant::fromValue(QDBusObjectPath(m_session)), QString()}, {}, [this](const QVariantMap &res) {
        const QString token = res.value(QStringLiteral("restore_token")).toString();
        if (!token.isEmpty()) QSettings().setValue(QStringLiteral("portal/restore_token"), token);

        // streams: a(ua{sv})
        uint nodeId = 0;
        const auto arg = res.value(QStringLiteral("streams")).value<QDBusArgument>();
        arg.beginArray();
        while (!arg.atEnd()) {
            uint id = 0;
            QVariantMap props;
            arg.beginStructure();
            arg >> id >> props;
            arg.endStructure();
            if (!nodeId) nodeId = id;
        }
        arg.endArray();
        if (!nodeId) return fail(QStringLiteral("Portal returned no streams"));
        openRemote(nodeId);
    });
}

void PortalCapture::openRemote(uint nodeId)
{
    auto msg = QDBusMessage::createMethodCall(kService, kPath, kIface, QStringLiteral("OpenPipeWireRemote"));
    msg.setArguments({QVariant::fromValue(QDBusObjectPath(m_session)), QVariantMap{}});
    auto *w = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(msg), this);
    connect(w, &QDBusPendingCallWatcher::finished, this, [this, nodeId](QDBusPendingCallWatcher *w) {
        w->deleteLater();
        QDBusPendingReply<QDBusUnixFileDescriptor> r = *w;
        if (r.isError()) return fail(QStringLiteral("OpenPipeWireRemote failed: %1").arg(r.error().message()));
        const int fd = fcntl(r.value().fileDescriptor(), F_DUPFD_CLOEXEC, 3); // PipeWire takes ownership
        if (fd < 0) return fail(QStringLiteral("Could not dup PipeWire fd"));

        m_stream = std::make_unique<PipeWireSourceStream>();
        m_stream->setAllowDmaBuf(false); // ask for SHM/memfd buffers: plain CPU-readable pixels
        m_stream->setMaxFramerate({3, 1});
        m_stream->setUsageHint(PipeWireSourceStream::UsageHint::EncodeSoftware);
        connect(m_stream.get(), &PipeWireSourceStream::frameReceived, this, &PortalCapture::onFrame);
        connect(m_stream.get(), &PipeWireSourceStream::stopStreaming, this, [this] {
            qInfo() << "PipeWire stream stopped";
            stop();
        }, Qt::QueuedConnection); // never delete the stream from inside its own signal
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wdeprecated-declarations"
        const bool ok = m_stream->createStream(nodeId, fd); // the portal hands out node ids
#pragma GCC diagnostic pop
        if (!ok) return fail(QStringLiteral("PipeWire stream failed: %1").arg(m_stream->error()));
        qInfo() << "Capturing PipeWire node" << nodeId;
        Q_EMIT started();
    });
}

void PortalCapture::onFrame(const PipeWireFrame &f)
{
    const qint64 now = QDateTime::currentMSecsSinceEpoch();
    if (now - m_lastFrameMs < kMinFrameIntervalMs) return;
    if (!f.dataFrame) {
        if (!m_warnedDmaBuf) qWarning() << "Received a frame without CPU data (DMA-BUF?) - skipping";
        m_warnedDmaBuf = true;
        return;
    }
    QImage img = f.dataFrame->toImage(); // may alias the PipeWire buffer -> deep copy below
    if (img.isNull()) return;
    m_lastFrameMs = now;
    img = img.width() > kMaxWidth ? img.scaledToWidth(kMaxWidth, Qt::SmoothTransformation) : img.copy();
    Q_EMIT frame(img.convertToFormat(QImage::Format_RGB32));
}

void PortalCapture::setActive(bool active)
{
    if (m_stream) m_stream->setActive(active);
}

void PortalCapture::onSessionClosed()
{
    qInfo() << "Portal session closed";
    m_session.clear();
    stop();
}

void PortalCapture::stop()
{
    const bool was = m_stream || !m_session.isEmpty();
    m_pending = nullptr;
    if (m_stream) {
        m_stream->disconnect(this);
        m_stream.reset();
    }
    if (!m_session.isEmpty()) {
        auto msg = QDBusMessage::createMethodCall(kService, m_session, QStringLiteral("org.freedesktop.portal.Session"), QStringLiteral("Close"));
        QDBusConnection::sessionBus().asyncCall(msg);
        m_session.clear();
    }
    if (was) Q_EMIT stopped();
}

void PortalCapture::fail(const QString &reason)
{
    qWarning() << "Capture:" << reason;
    stop();
    Q_EMIT failed(reason);
}
