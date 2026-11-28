#pragma once
// Encode trimmed frames to H.264 mp4 (in memory, via ffmpeg) and POST them to the ABP server.
#include "ringbuffer.h"

#include <QObject>
#include <QUrl>
#include <functional>

QUrl serverUrl();                       // $ABP_SERVER > QSettings "server" > http://localhost:8000
QUrl dashboardUrl(const QString &jobId = {});

// Blocking; safe to call from a worker thread. Returns mp4 bytes or empty + *error.
QByteArray encodeMp4(const FrameList &frames, int fps, QString *error);

// Async multipart POST {video, complaint} -> /reports. Callback gets job_id or an error.
void uploadReport(const QByteArray &mp4, const QString &complaint,
                  QObject *context, std::function<void(const QString &jobId, const QString &error)> done);
