#pragma once
#include <QObject>
#include <QPointer>

class QAction;
class QMenu;
class QSystemTrayIcon;
class Recorder;
class ReportDialog;

class TrayApp : public QObject
{
    Q_OBJECT
public:
    explicit TrayApp(bool allowCapture, QObject *parent = nullptr);
    Recorder *recorder() const { return m_recorder; }
    void openReport();

private:
    void refresh();

    Recorder *m_recorder;
    bool m_allowCapture;
    QSystemTrayIcon *m_tray;
    QMenu *m_menu;
    QAction *m_status, *m_report, *m_toggle, *m_stop, *m_source, *m_clear;
    QPointer<ReportDialog> m_dialog;
};
