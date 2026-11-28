#pragma once
// Samples the latest captured image at ~3 fps, JPEG-encodes it into the in-memory ring buffer.
#include "ringbuffer.h"

#include <QElapsedTimer>
#include <QImage>
#include <QObject>
#include <QTimer>

class PortalCapture;

class Recorder : public QObject
{
    Q_OBJECT
public:
    enum class State { Idle, Starting, Recording, Paused };
    static constexpr int kFps = 3;

    explicit Recorder(QObject *parent = nullptr);

    void start();
    void setPaused(bool paused);
    void stop();          // end capture and wipe the buffer (nothing kept once we stop recording)
    void chooseSource();  // forget the remembered screen/window and ask again (KDE picker)
    void clear() { m_buffer.clear(); Q_EMIT changed(); }
    State state() const { return m_state; }
    const RingBuffer &buffer() const { return m_buffer; }
    FrameList snapshot() const { return m_buffer.snapshot(); }

    // Used by --selftest to inject synthetic frames.
    void appendImage(const QImage &img, qint64 tsMs);
    qint64 nowMs() const { return m_clock.elapsed(); }

Q_SIGNALS:
    void changed();
    void error(const QString &message);

private:
    void sample();
    void setState(State s);

    PortalCapture *m_capture;
    RingBuffer m_buffer;
    QTimer m_timer;
    QElapsedTimer m_clock;
    QImage m_latest;
    bool m_latestFresh = false;
    QByteArray m_lastJpeg;
    State m_state = State::Idle;
};

QByteArray encodeJpeg(const QImage &img, int quality = 70);
