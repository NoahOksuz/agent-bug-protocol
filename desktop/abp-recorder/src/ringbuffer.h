#pragma once
// In-memory rolling buffer of JPEG frames. Never touches disk.
#include <QByteArray>
#include <QVector>
#include <deque>

struct Frame {
    qint64 tsMs = 0;   // monotonic capture time (ms)
    QByteArray jpeg;   // implicitly shared: duplicate frames cost nothing
};
using FrameList = QVector<Frame>;

class RingBuffer
{
public:
    explicit RingBuffer(qint64 retentionMs = 120'000) : m_retentionMs(retentionMs) {}

    void append(qint64 tsMs, const QByteArray &jpeg)
    {
        m_frames.push_back({tsMs, jpeg});
        while (!m_frames.empty() && m_frames.front().tsMs < tsMs - m_retentionMs)
            m_frames.pop_front();
    }
    void clear() { m_frames.clear(); }
    FrameList snapshot() const { return FrameList(m_frames.begin(), m_frames.end()); }
    int size() const { return int(m_frames.size()); }
    qint64 spanMs() const { return m_frames.empty() ? 0 : m_frames.back().tsMs - m_frames.front().tsMs; }
    qint64 retentionMs() const { return m_retentionMs; }
    qint64 bytes() const
    {
        // Counts unique payloads only roughly (shared duplicates counted once per run).
        qint64 n = 0;
        const char *prev = nullptr;
        for (const auto &f : m_frames) {
            if (f.jpeg.constData() != prev) n += f.jpeg.size();
            prev = f.jpeg.constData();
        }
        return n;
    }

private:
    std::deque<Frame> m_frames;
    qint64 m_retentionMs;
};
