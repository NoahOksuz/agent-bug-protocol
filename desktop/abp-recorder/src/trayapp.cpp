#include "trayapp.h"
#include "recorder.h"
#include "reportdialog.h"
#include "sender.h"

#include <QApplication>
#include <QDesktopServices>
#include <QMenu>
#include <QPainter>
#include <QSettings>
#include <QSystemTrayIcon>

#ifdef ABP_HAVE_GLOBALACCEL
#include <KGlobalAccel>
#endif

static QIcon stateIcon(Recorder::State s)
{
    QPixmap pm(64, 64);
    pm.fill(Qt::transparent);
    QPainter p(&pm);
    p.setRenderHint(QPainter::Antialiasing);
    switch (s) {
    case Recorder::State::Recording:
        p.setPen(QPen(Qt::white, 4));
        p.setBrush(QColor(0xe5, 0x39, 0x35));
        p.drawEllipse(QRectF(6, 6, 52, 52));
        break;
    case Recorder::State::Paused:
        p.setPen(Qt::NoPen);
        p.setBrush(QColor(0x9e, 0x9e, 0x9e));
        p.drawEllipse(QRectF(4, 4, 56, 56));
        p.setBrush(Qt::white);
        p.drawRect(QRectF(22, 18, 7, 28));
        p.drawRect(QRectF(35, 18, 7, 28));
        break;
    default: // idle / starting: hollow ring
        p.setPen(QPen(QColor(0x9e, 0x9e, 0x9e), 6));
        p.setBrush(Qt::NoBrush);
        p.drawEllipse(QRectF(7, 7, 50, 50));
        break;
    }
    return QIcon(pm);
}

TrayApp::TrayApp(bool allowCapture, QObject *parent)
    : QObject(parent), m_recorder(new Recorder(this)), m_allowCapture(allowCapture),
      m_tray(new QSystemTrayIcon(this)), m_menu(new QMenu)
{
    m_status = m_menu->addAction(QString());
    m_status->setEnabled(false);
    m_menu->addSeparator();
    m_report = m_menu->addAction(QIcon::fromTheme(QStringLiteral("tools-report-bug")), tr("Report bug..."), this, &TrayApp::openReport);
    m_report->setObjectName(QStringLiteral("report_bug"));
    m_toggle = m_menu->addAction(QString(), this, [this] {
        switch (m_recorder->state()) {
        case Recorder::State::Idle:
            if (m_allowCapture) m_recorder->start();
            else m_tray->showMessage(tr("ABP Recorder"), tr("Capture disabled (--no-capture)."));
            break;
        case Recorder::State::Recording: m_recorder->setPaused(true); break;
        case Recorder::State::Paused: m_recorder->setPaused(false); break;
        case Recorder::State::Starting: break;
        }
    });
    m_stop = m_menu->addAction(QIcon::fromTheme(QStringLiteral("media-playback-stop")), tr("Stop recording (discard buffer)"),
                               this, [this] { m_recorder->stop(); });
    m_source = m_menu->addAction(QIcon::fromTheme(QStringLiteral("video-display")), tr("Choose screen or window..."), this, [this] {
        if (m_allowCapture) m_recorder->chooseSource();
        else m_tray->showMessage(tr("ABP Recorder"), tr("Capture disabled (--no-capture)."));
    });
    m_clear = m_menu->addAction(QIcon::fromTheme(QStringLiteral("edit-clear-history")), tr("Clear buffer"), this, [this] { m_recorder->clear(); });
    auto *retention = m_menu->addAction(tr("Retention: %1s (memory only)").arg(m_recorder->buffer().retentionMs() / 1000));
    retention->setEnabled(false);
    m_menu->addSeparator();
    m_menu->addAction(QIcon::fromTheme(QStringLiteral("internet-web-browser")), tr("Open dashboard"), this,
                      [] { QDesktopServices::openUrl(dashboardUrl()); });
    m_menu->addAction(QIcon::fromTheme(QStringLiteral("application-exit")), tr("Quit"), qApp, &QApplication::quit);

    m_tray->setContextMenu(m_menu);
    connect(m_tray, &QSystemTrayIcon::activated, this, [this](QSystemTrayIcon::ActivationReason r) {
        if (r == QSystemTrayIcon::Trigger) openReport();
    });
    connect(m_menu, &QMenu::aboutToShow, this, &TrayApp::refresh);
    connect(m_recorder, &Recorder::changed, this, &TrayApp::refresh);
    connect(m_recorder, &Recorder::error, this, [this](const QString &msg) {
        m_tray->showMessage(tr("ABP Recorder"), tr("Recording not started: %1").arg(msg), QSystemTrayIcon::Warning);
    });

#ifdef ABP_HAVE_GLOBALACCEL
    KGlobalAccel::self()->setDefaultShortcut(m_report, {QKeySequence(Qt::META | Qt::SHIFT | Qt::Key_B)});
    KGlobalAccel::self()->setShortcut(m_report, {QKeySequence(Qt::META | Qt::SHIFT | Qt::Key_B)});
#endif

    refresh();
    m_tray->show();

    // Permission was granted before (restore_token stored): resume silently. Otherwise wait for "Start recording".
    if (m_allowCapture && !QSettings().value(QStringLiteral("portal/restore_token")).toString().isEmpty())
        m_recorder->start();
    else if (m_allowCapture)
        m_tray->showMessage(tr("ABP Recorder"), tr("Click the tray icon menu > Start recording. "
                                                   "The last 120 s stay in memory only, until you report a bug."));
}

void TrayApp::refresh()
{
    const auto s = m_recorder->state();
    const auto &buf = m_recorder->buffer();
    const QString held = tr("%1s buffered in memory").arg(buf.spanMs() / 1000);
    QString status, toggle;
    switch (s) {
    case Recorder::State::Idle: status = tr("Not recording"); toggle = tr("Start recording"); break;
    case Recorder::State::Starting: status = tr("Waiting for screen-share permission..."); toggle = tr("Starting..."); break;
    case Recorder::State::Recording: status = tr("Recording - %1").arg(held); toggle = tr("Pause recording"); break;
    case Recorder::State::Paused: status = tr("Paused - %1").arg(held); toggle = tr("Resume recording"); break;
    }
    m_status->setText(status);
    m_toggle->setText(toggle);
    m_toggle->setEnabled(s != Recorder::State::Starting);
    m_toggle->setIcon(QIcon::fromTheme(s == Recorder::State::Recording ? QStringLiteral("media-playback-pause")
                                                                        : QStringLiteral("media-record")));
    m_clear->setEnabled(buf.size() > 0);
    m_stop->setEnabled(s != Recorder::State::Idle);
    m_source->setEnabled(s != Recorder::State::Starting);
    m_tray->setIcon(stateIcon(s));
    m_tray->setToolTip(tr("ABP Recorder: %1").arg(status));
}

void TrayApp::openReport()
{
    if (m_dialog) {
        m_dialog->raise();
        m_dialog->activateWindow();
        return;
    }
    FrameList snap = m_recorder->snapshot(); // frozen copy; recording keeps rolling in the background
    if (snap.isEmpty()) {
        m_tray->showMessage(tr("ABP Recorder"), m_recorder->state() == Recorder::State::Idle
                                                    ? tr("Nothing buffered - start recording first.")
                                                    : tr("Nothing buffered yet - try again in a few seconds."));
        return;
    }
    m_dialog = new ReportDialog(std::move(snap), Recorder::kFps);
    m_dialog->setAttribute(Qt::WA_DeleteOnClose);
    connect(m_dialog, &ReportDialog::reported, this, [this](const QString &jobId) {
        QDesktopServices::openUrl(dashboardUrl(jobId));
        m_tray->showMessage(tr("Reported"), tr("Reported. Agent is reproducing..."));
    });
    m_dialog->show();
    m_dialog->raise();
    m_dialog->activateWindow();
}
