#include "recorder.h"
#include "portalcapture.h"

#include <QBuffer>
#include <QSettings>

QByteArray encodeJpeg(const QImage &img, int quality)
{
    QByteArray out;
    QBuffer buf(&out);
    buf.open(QIODevice::WriteOnly);
    img.save(&buf, "JPEG", quality);
    return out;
}

Recorder::Recorder(QObject *parent) : QObject(parent), m_capture(new PortalCapture(this))
{
    m_clock.start();
    m_timer.setInterval(1000 / kFps);
    connect(&m_timer, &QTimer::timeout, this, &Recorder::sample);

    connect(m_capture, &PortalCapture::frame, this, [this](const QImage &img) {
        m_latest = img;
        m_latestFresh = true;
    });
    connect(m_capture, &PortalCapture::started, this, [this] {
        setState(State::Recording);
        m_timer.start();
    });
    connect(m_capture, &PortalCapture::stopped, this, [this] {
        m_timer.stop();
        m_latest = {};
        m_lastJpeg.clear();
        setState(State::Idle);
    });
    connect(m_capture, &PortalCapture::failed, this, [this](const QString &reason) {
        m_timer.stop();
        setState(State::Idle);
        Q_EMIT error(reason);
    });
}

void Recorder::start()
{
    if (m_state != State::Idle) return;
    setState(State::Starting);
    m_capture->start();
}

void Recorder::stop()
{
    if (m_state != State::Idle) m_capture->stop(); // emits stopped -> Idle
    m_timer.stop();
    setState(State::Idle);
    clear();
}

void Recorder::chooseSource()
{
    QSettings().remove(QStringLiteral("portal/restore_token")); // otherwise the portal silently reuses the old choice
    stop();
    start();
}

void Recorder::setPaused(bool paused)
{
    if (paused && m_state == State::Recording) {
        m_timer.stop();
        m_capture->setActive(false);
        setState(State::Paused);
    } else if (!paused && m_state == State::Paused) {
        m_capture->setActive(true);
        m_lastJpeg.clear(); // don't bridge the pause with a stale frame
        m_latestFresh = false;
        m_timer.start();
        setState(State::Recording);
    }
}

void Recorder::sample()
{
    if (m_latestFresh) {
        m_lastJpeg = encodeJpeg(m_latest);
        m_latestFresh = false;
    }
    // KWin only sends frames on damage: repeat the last frame (shared bytes, no extra memory) to keep 3 fps timing.
    if (!m_lastJpeg.isEmpty()) {
        m_buffer.append(nowMs(), m_lastJpeg);
        Q_EMIT changed();
    }
}

void Recorder::appendImage(const QImage &img, qint64 tsMs)
{
    m_buffer.append(tsMs, encodeJpeg(img));
}

void Recorder::setState(State s)
{
    if (m_state == s) return;
    m_state = s;
    Q_EMIT changed();
}
