// ABP Recorder - retroactive bug capture for Agent Bug Protocol.
#include "portalcapture.h"
#include "recorder.h"
#include "sender.h"
#include "trayapp.h"

#include <QApplication>
#include <QCommandLineParser>
#include <QElapsedTimer>
#include <QFile>
#include <QIcon>
#include <QPainter>
#include <QTextStream>
#include <QTimer>
#include <QWidget>
#include <cmath>

static QImage syntheticFrame(int i, int fps)
{
    QImage img(1280, 720, QImage::Format_RGB32);
    img.fill(QColor(0xf5, 0xf5, 0xf5));
    QPainter p(&img);
    p.setRenderHint(QPainter::Antialiasing);
    p.fillRect(0, 0, 1280, 64, QColor(0x2d, 0x3e, 0x50));
    p.setPen(Qt::white);
    p.setFont(QFont(QStringLiteral("Sans"), 22, QFont::Bold));
    p.drawText(24, 42, QStringLiteral("ABP selftest shop"));
    const char *steps[] = {"Open product page", "Click 'Add to cart'", "Open cart", "Apply coupon SAVE10", "Total did not change (bug)"};
    const int step = qMin(4, i / (fps * 8));
    p.setPen(Qt::black);
    p.setFont(QFont(QStringLiteral("Sans"), 30));
    p.drawText(QRect(0, 200, 1280, 80), Qt::AlignCenter, QStringLiteral("Step %1: %2").arg(step + 1).arg(steps[step]));
    p.setFont(QFont(QStringLiteral("Monospace"), 20));
    p.drawText(QRect(0, 320, 1280, 60), Qt::AlignCenter, QStringLiteral("frame %1  t=%2s").arg(i).arg(i / double(fps), 0, 'f', 1));
    // a moving "cursor" so every frame differs
    p.setBrush(QColor(0xe5, 0x39, 0x35));
    p.setPen(Qt::NoPen);
    p.drawEllipse(QPointF(100 + (i * 37) % 1080, 500 + 80 * std::sin(i / 5.0)), 18, 18);
    return img;
}

static int selftest(Recorder &rec, bool upload, const QString &outPath)
{
    QTextStream out(stdout);
    constexpr int seconds = 40;
    const int n = seconds * Recorder::kFps;
    for (int i = 0; i < n; ++i) rec.appendImage(syntheticFrame(i, Recorder::kFps), i * 1000 / Recorder::kFps);
    out << "buffer: " << rec.buffer().size() << " frames, " << rec.buffer().spanMs() / 1000.0 << " s, "
        << rec.buffer().bytes() / 1e6 << " MB of JPEG (memory)\n";

    // Trim as the dialog would: drop the first 3 s and the last 1 s.
    const FrameList snap = rec.snapshot();
    const FrameList trimmed = snap.mid(3 * Recorder::kFps, snap.size() - 4 * Recorder::kFps);
    out << "trimmed: " << trimmed.size() << " frames (" << trimmed.size() / double(Recorder::kFps) << " s)\n";

    QElapsedTimer t;
    t.start();
    QString err;
    const QByteArray mp4 = encodeMp4(trimmed, Recorder::kFps, &err);
    if (mp4.isEmpty()) {
        out << "ENCODE FAILED: " << err << "\n";
        return 1;
    }
    out << "encoded: " << mp4.size() / 1e6 << " MB mp4 in " << t.elapsed() << " ms (in memory)\n";
    out.flush();
    if (!outPath.isEmpty()) { // explicit opt-in for verification only
        QFile f(outPath);
        if (f.open(QIODevice::WriteOnly)) f.write(mp4);
        out << "wrote " << outPath << "\n";
    }
    if (!upload) return 0;

    int rc = 1;
    out << "uploading to " << serverUrl().toString() << "/reports ...\n";
    out.flush();
    uploadReport(mp4, QStringLiteral("ABP selftest"), qApp, [&](const QString &jobId, const QString &e) {
        if (jobId.isEmpty()) out << "UPLOAD FAILED: " << e << "\n";
        else { out << "job_id: " << jobId << "\ndashboard: " << dashboardUrl(jobId).toString() << "\n"; rc = 0; }
        qApp->quit();
    });
    qApp->exec();
    return rc;
}

int main(int argc, char **argv)
{
    if (!qEnvironmentVariableIsSet("QT_FORCE_STDERR_LOGGING")) qputenv("QT_FORCE_STDERR_LOGGING", "1"); // logs to terminal, not journal
    QApplication app(argc, argv);
    QApplication::setApplicationName(QStringLiteral("abp-recorder"));
    QApplication::setOrganizationName(QStringLiteral("abp"));
    QApplication::setApplicationDisplayName(QStringLiteral("ABP Recorder"));
    QApplication::setDesktopFileName(QStringLiteral("abp-recorder"));
    QApplication::setQuitOnLastWindowClosed(false);
    QApplication::setWindowIcon(QIcon::fromTheme(QStringLiteral("media-record")));

    QCommandLineParser cli;
    cli.setApplicationDescription(QStringLiteral("Agent Bug Protocol recorder: keeps the last 120 s of screen in memory."));
    cli.addHelpOption();
    QCommandLineOption optSelftest(QStringLiteral("selftest"), QStringLiteral("Fill buffer with synthetic frames, trim + encode (no GUI, no portal)."));
    QCommandLineOption optUpload(QStringLiteral("upload"), QStringLiteral("With --selftest: POST the result to the server."));
    QCommandLineOption optOut(QStringLiteral("out"), QStringLiteral("With --selftest: also write the mp4 here (verification only)."), QStringLiteral("file"));
    QCommandLineOption optNoCapture(QStringLiteral("no-capture"), QStringLiteral("Tray UI only; never contact the screencast portal."));
    QCommandLineOption optFake(QStringLiteral("fake-frames"), QStringLiteral("Pre-fill the buffer with synthetic frames (UI testing)."));
    QCommandLineOption optReport(QStringLiteral("report-now"), QStringLiteral("Open the Report dialog right away (e.g. bind to a custom shortcut)."));
    QCommandLineOption optProbe(QStringLiteral("portal-probe"), QStringLiteral("Create and close a ScreenCast portal session (no UI, no capture)."));
    cli.addOptions({optSelftest, optUpload, optOut, optNoCapture, optFake, optReport, optProbe});
    cli.process(app);

    if (cli.isSet(optProbe)) {
        PortalCapture pc;
        QObject::connect(&pc, &PortalCapture::stopped, &app, &QApplication::quit);
        QObject::connect(&pc, &PortalCapture::failed, &app, [] { qApp->exit(1); });
        pc.probe();
        return app.exec();
    }
    if (cli.isSet(optSelftest)) {
        Recorder rec;
        return selftest(rec, cli.isSet(optUpload), cli.value(optOut));
    }

    TrayApp tray(!cli.isSet(optNoCapture));
    if (cli.isSet(optFake)) {
        const int n = 40 * Recorder::kFps;
        const qint64 base = tray.recorder()->nowMs();
        for (int i = 0; i < n; ++i) tray.recorder()->appendImage(syntheticFrame(i, Recorder::kFps), base + i * 1000 / Recorder::kFps);
    }
    if (cli.isSet(optReport)) QTimer::singleShot(0, &tray, &TrayApp::openReport);
    if (const QString grab = qEnvironmentVariable("ABP_GRAB_DIALOG"); !grab.isEmpty()) { // dev aid
        QTimer::singleShot(1500, &app, [grab] {
            for (QWidget *w : QApplication::topLevelWidgets())
                if (w->isVisible() && w->inherits("ReportDialog")) w->grab().save(grab);
            qApp->quit();
        });
    }
    return app.exec();
}
