#include "sender.h"
#include "recorder.h"

#include <QBuffer>
#include <QCoreApplication>
#include <QHttpMultiPart>
#include <QImageReader>
#include <QJsonDocument>
#include <QJsonObject>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QProcess>
#include <QSettings>

#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

QUrl serverUrl()
{
    QString s = qEnvironmentVariable("ABP_SERVER");
    if (s.isEmpty()) s = QSettings().value(QStringLiteral("server"), QStringLiteral("http://localhost:8000")).toString();
    while (s.endsWith(u'/')) s.chop(1);
    return QUrl(s);
}

QUrl dashboardUrl(const QString &jobId)
{
    QUrl u = serverUrl();
    u.setPath(QStringLiteral("/"));
    if (!jobId.isEmpty()) u.setFragment(jobId);
    return u;
}

static QSize jpegSize(const QByteArray &jpeg)
{
    QBuffer b(const_cast<QByteArray *>(&jpeg));
    b.open(QIODevice::ReadOnly);
    return QImageReader(&b, "JPEG").size();
}

QByteArray encodeMp4(const FrameList &frames, int fps, QString *error)
{
    auto setErr = [error](const QString &e) { if (error) *error = e; return QByteArray(); };
    if (frames.isEmpty()) return setErr(QStringLiteral("no frames"));

    // The mp4 is written into an anonymous memory file (memfd): seekable for a proper moov atom,
    // but it never exists on any filesystem. ffmpeg reaches it through /proc/<pid>/fd/<n>.
    const int fd = memfd_create("abp-recording", MFD_CLOEXEC);
    if (fd < 0) return setErr(QStringLiteral("memfd_create failed"));
    const QString outPath = QStringLiteral("/proc/%1/fd/%2").arg(getpid()).arg(fd);

    const QSize size = jpegSize(frames.first().jpeg);
    QProcess ff;
    ff.setProcessChannelMode(QProcess::SeparateChannels);
    ff.setStandardOutputFile(QProcess::nullDevice());
    ff.start(QStringLiteral("ffmpeg"), {
        "-hide_banner", "-loglevel", "error", "-y",
        "-f", "image2pipe", "-framerate", QString::number(fps), "-c:v", "mjpeg", "-i", "-",
        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2:out_range=tv,format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", "-f", "mp4", outPath,
    });
    if (!ff.waitForStarted(5000)) { close(fd); return setErr(QStringLiteral("could not start ffmpeg")); }

    for (const auto &f : frames) {
        QByteArray jpeg = f.jpeg;
        if (jpegSize(jpeg) != size) { // resolution changed mid-buffer: normalise so the encoder stays happy
            QImage img;
            img.loadFromData(jpeg, "JPEG");
            jpeg = encodeJpeg(img.scaled(size, Qt::IgnoreAspectRatio, Qt::SmoothTransformation));
        }
        ff.write(jpeg);
        while (ff.bytesToWrite() > (4 << 20) && ff.waitForBytesWritten(10000)) {}
    }
    while (ff.bytesToWrite() > 0 && ff.waitForBytesWritten(10000)) {}
    ff.closeWriteChannel();
    if (!ff.waitForFinished(180000) || ff.exitStatus() != QProcess::NormalExit || ff.exitCode() != 0) {
        const QString msg = QString::fromLocal8Bit(ff.readAllStandardError()).trimmed();
        close(fd);
        return setErr(QStringLiteral("ffmpeg failed: %1").arg(msg.isEmpty() ? ff.errorString() : msg));
    }

    struct stat st{};
    fstat(fd, &st);
    QByteArray mp4(st.st_size, Qt::Uninitialized);
    const ssize_t n = pread(fd, mp4.data(), mp4.size(), 0);
    close(fd);
    if (n != mp4.size() || mp4.isEmpty()) return setErr(QStringLiteral("could not read encoded video"));
    return mp4;
}

void uploadReport(const QByteArray &mp4, const QString &complaint, QObject *context,
                  std::function<void(const QString &, const QString &)> done)
{
    auto *nam = new QNetworkAccessManager(context);
    auto *multi = new QHttpMultiPart(QHttpMultiPart::FormDataType);

    QHttpPart video;
    video.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("video/mp4"));
    video.setHeader(QNetworkRequest::ContentDispositionHeader,
                    QStringLiteral("form-data; name=\"video\"; filename=\"abp-recording.mp4\""));
    video.setBody(mp4);
    multi->append(video);

    QHttpPart text;
    text.setHeader(QNetworkRequest::ContentTypeHeader, QStringLiteral("text/plain; charset=utf-8"));
    text.setHeader(QNetworkRequest::ContentDispositionHeader, QStringLiteral("form-data; name=\"complaint\""));
    text.setBody(complaint.toUtf8());
    multi->append(text);

    QUrl url = serverUrl();
    url.setPath(QStringLiteral("/reports"));
    QNetworkRequest req(url);
    req.setTransferTimeout(120000);
    QNetworkReply *reply = nam->post(req, multi);
    multi->setParent(reply);
    QObject::connect(reply, &QNetworkReply::finished, context, [reply, nam, done] {
        const QByteArray body = reply->readAll();
        const QString jobId = QJsonDocument::fromJson(body).object().value(QStringLiteral("job_id")).toString();
        if (reply->error() != QNetworkReply::NoError || jobId.isEmpty())
            done({}, QStringLiteral("%1 %2").arg(reply->errorString(), QString::fromUtf8(body.left(300))));
        else
            done(jobId, {});
        reply->deleteLater();
        nam->deleteLater();
    });
}
