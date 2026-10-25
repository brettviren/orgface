;;; convert.el --- org conversions for orgface  -*- lexical-binding: t; -*-

;; SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
;; SPDX-License-Identifier: GPL-3.0-or-later

;; Loaded into the managed `emacs --daemon' by `orgface convert' the first
;; time it needs Emacs.  It is a file of its own, rather than part of
;; bootstrap.el, so that a daemon which started before it existed can still
;; be given it: the CLI loads it on demand, whatever the daemon has.
;;
;; Each function returns a base64 UTF-8 JSON string, as bootstrap.el's do.
;; What is converted is always a file the CLI made for the purpose, in a
;; directory of its own, so that the exporters which write files beside their
;; input cannot overwrite anything of anyone's.

;;; Code:

(require 'org)
(require 'ox)
(require 'json)
(require 'base64)

;; Bumped with any change here: the CLI loads this file again into a daemon
;; that has an older one.  The number is repeated in emacs.py.
(defconst orgface-convert-version "2"
  "Which version of this file is loaded.")

(defun orgface-convert--payload (object)
  "Encode OBJECT as base64 UTF-8 JSON."
  (base64-encode-string
   (encode-coding-string (json-serialize object) 'utf-8)
   t))

(defun orgface-convert-available (feature)
  "Whether the library FEATURE, named as a string, can be loaded."
  (orgface-convert--payload
   (list :available (if (or (featurep (intern feature))
                            (locate-library feature))
                        t :false))))

(defun orgface-convert--visit (path directory)
  "Run in a buffer visiting PATH, whose relative links resolve from DIRECTORY."
  (let ((buffer (find-file-noselect (expand-file-name path) t)))
    (with-current-buffer buffer
      (when (and directory (not (equal directory "")))
        (setq default-directory (file-name-as-directory directory))))
    buffer))

(defun orgface-convert-export (path library backend directory)
  "Export the org file PATH with the org-export BACKEND, as text.

LIBRARY, a string, is loaded first; it is the ox- library that defines
BACKEND.  Relative links and includes are resolved from DIRECTORY."
  (unless (require (intern library) nil t)
    (error "%s is not available in this Emacs; check your init file" library))
  (let ((buffer (orgface-convert--visit path directory)))
    (unwind-protect
        (with-current-buffer buffer
          (let ((org-export-with-broken-links t))
            (orgface-convert--payload
             (list :kind "text"
                   :text (org-export-as (intern backend))))))
      (kill-buffer buffer))))

(defun orgface-convert--new-buffers (before)
  "The buffers that exist now and were not in the list BEFORE."
  (seq-remove (lambda (buffer) (memq buffer before)) (buffer-list)))

(defun orgface-convert-call (path library function directory)
  "Call FUNCTION, named as a string, in a buffer visiting the org file PATH.

LIBRARY, a string or the empty string, is loaded first.  FUNCTION is one
of org's export commands: those called `-export-to-' write a file and
return its name; those called `-export-as-' fill a buffer.  Both are
answered, the first with the file's name and the second with its text.
Any other function is taken to return a string, or a buffer."
  (unless (equal library "")
    (unless (require (intern library) nil t)
      (error "%s is not available in this Emacs; check your init file"
             library)))
  (let ((symbol (intern function)))
    (unless (fboundp symbol)
      (error "%s is not a function in this Emacs" function))
    (let* ((buffer (orgface-convert--visit path directory))
           (before (buffer-list))
           (org-export-show-temporary-export-buffer nil)
           (org-export-with-broken-links t)
           (home (file-name-directory (expand-file-name path)))
           ;; Org writes its output where `default-directory' is, which
           ;; was set to where the document came from: that would put
           ;; files in someone's directory.  They go beside PATH instead.
           (place (lambda (original extension &optional subtreep pub-dir)
                    (funcall original extension subtreep (or pub-dir home))))
           ;; The same for the LaTeX run, which happens where it is started.
           (keep (lambda (original file &rest arguments)
                   (let ((default-directory
                          (file-name-directory (expand-file-name file))))
                     (apply original file arguments))))
           ;; And what that run reads -- pictures named relative to the
           ;; document -- is still looked for where the document is.
           (process-environment
            (cons (concat "TEXINPUTS=" (directory-file-name (or directory home)) ":")
                  process-environment))
           (result nil)
           (made nil))
      (advice-add 'org-export-output-file-name :around place)
      (advice-add 'org-latex-compile :around keep)
      (unwind-protect
          (progn
            (setq result (with-current-buffer buffer (funcall symbol)))
            (setq made (orgface-convert--new-buffers before))
            (setq made (delq buffer made))
            (orgface-convert--payload
             (cond
              ((and (stringp result) (file-exists-p result))
               (list :kind "file" :path (expand-file-name result)))
              ((bufferp result)
               (list :kind "text"
                     :text (with-current-buffer result (buffer-string))))
              ((stringp result) (list :kind "text" :text result))
              (made
               (list :kind "text"
                     :text (with-current-buffer (car made) (buffer-string))))
              (t (error "%s produced nothing orgface can use" function)))))
        (advice-remove 'org-export-output-file-name place)
        (advice-remove 'org-latex-compile keep)
        (dolist (extra (orgface-convert--new-buffers before))
          (unless (eq extra buffer)
            (kill-buffer extra)))
        (kill-buffer buffer)))))

(provide 'orgface-convert)
;;; convert.el ends here
