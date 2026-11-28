#pragma once
// Preview of exactly what will be sent: frozen snapshot of the buffer, scrub + trim, complaint, Send/Discard.
#include "ringbuffer.h"

#include <QDialog>

class QLabel;
class QLineEdit;
class QListWidget;
class QPushButton;
class QSlider;

class ReportDialog : public QDialog
{
    Q_OBJECT
public:
    ReportDialog(FrameList snapshot, int fps, QWidget *parent = nullptr);
    ~ReportDialog() override;

Q_SIGNALS:
    void reported(const QString &jobId);

public:
    void reject() override;

protected:
    void resizeEvent(QResizeEvent *e) override;

private:
    void showFrame(int i);
    void updateTrim();
    void send();
    FrameList trimmed() const;

    FrameList m_frames; // frozen copy taken when the dialog opened
    int m_fps;
    QLabel *m_preview, *m_position, *m_summary, *m_status;
    QSlider *m_scrub, *m_start, *m_end;
    QListWidget *m_strip;
    QLineEdit *m_complaint;
    QPushButton *m_send, *m_discard;
};
