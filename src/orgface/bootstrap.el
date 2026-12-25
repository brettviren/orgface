;;; bootstrap.el --- daemon-side support for orgface  -*- lexical-binding: t; -*-

;; SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
;; SPDX-License-Identifier: GPL-3.0-or-later

;; Loaded into the managed `emacs --daemon' by orgface.  Every
;; function returns a base64-encoded UTF-8 JSON string so the CLI never has
;; to parse Emacs' printed representation of anything richer than a string.

;;; Code:

(require 'cl-lib)
(require 'org-capture)
(require 'seq)

(defconst orgface-version "6"
  "Protocol version, probed by the CLI to detect a bootstrapped daemon.

Bumped, along with BOOTSTRAP_VERSION in emacs.py, when functions are added:
a daemon still holding the old definitions then loads this file again.")

(defvar orgface--expiry-timer nil
  "Timer that shuts this daemon down once it has been idle long enough.")

(defun orgface--payload (object)
  "Encode OBJECT as base64 UTF-8 JSON."
  (base64-encode-string
   (encode-coding-string (json-serialize object) 'utf-8)
   t))

(defun orgface-expire ()
  "Save anything outstanding and shut the daemon down."
  (ignore-errors (save-some-buffers t))
  (kill-emacs 0))

(defun orgface-touch (seconds)
  "Restart the idle countdown, exiting after SECONDS of quiet.
A nil or non-positive SECONDS cancels expiry entirely."
  (when (timerp orgface--expiry-timer)
    (cancel-timer orgface--expiry-timer))
  (setq orgface--expiry-timer
        (when (and (numberp seconds) (> seconds 0))
          (run-at-time seconds nil #'orgface-expire)))
  nil)

(defun orgface--require (feature)
  "Load FEATURE, signalling a useful error if it is unavailable."
  (unless (require feature nil t)
    (error "%s is not available in this Emacs; check your init file" feature)))

(defun orgface--require-roam ()
  "Load org-roam, signalling a useful error if unavailable."
  (orgface--require 'org-roam))

(defun orgface--require-dailies ()
  "Load org-roam dailies, signalling a useful error if unavailable."
  (orgface--require 'org-roam-dailies))

(defun orgface--stored-file (marker)
  "The file org-capture last stored into, per MARKER, or nil.

The capture happens in an indirect buffer, so the base buffer is the one
holding the file name once that indirect buffer has been killed."
  (when (and (markerp marker) (marker-buffer marker))
    (buffer-file-name (or (buffer-base-buffer (marker-buffer marker))
                          (marker-buffer marker)))))

(defun orgface--with-capture-frame (thunk)
  "Call THUNK, deleting this emacsclient frame once the capture finalises.

Evaluated inside the frame `emacsclient -t' (or -c) just created, which
emacsclient keeps alive until it is deleted.  Finishing or aborting the
capture therefore has to delete that frame, otherwise the caller is left
sitting in Emacs with no obvious way back to the shell.

Only a frame emacsclient owns is ever deleted, so an unexpected
`selected-frame' cannot cost the daemon its own."
  (let ((frame (selected-frame))
        (hook nil))
    (setq hook
          (lambda ()
            (remove-hook 'org-capture-after-finalize-hook hook)
            (when (and (frame-live-p frame)
                       (frame-parameter frame 'client)
                       (cdr (frame-list)))
              (ignore-errors (delete-frame frame)))))
    (add-hook 'org-capture-after-finalize-hook hook)
    (condition-case err
        (funcall thunk)
      (error
       (remove-hook 'org-capture-after-finalize-hook hook)
       (signal (car err) (cdr err))))))

(defun orgface--split-template (entry)
  "Split org-roam capture template ENTRY into (HEAD BODY REST).

HEAD is the positional prefix up to but excluding the template body, and
REST is the trailing property list.  Note that org-roam's template syntax
is not `org-capture-templates' syntax: the body sits where org-capture
keeps its target, and the target travels in REST as `:target'.  The
patterns below deliberately mirror `org-roam-capture--convert-template',
which is what will ultimately parse whatever we hand back.

Returns nil for a two element prefix group or anything unrecognised."
  (pcase entry
    (`(,_key ,_desc) nil)
    (`(,key ,desc ,type ignore ,body . ,rest)
     (list (list key desc type 'ignore) body rest))
    (`(,key ,desc ,type (function ignore) ,body . ,rest)
     (list (list key desc type '(function ignore)) body rest))
    (`(,key ,desc ,type ,body . ,rest)
     (list (list key desc type) body rest))
    (_ nil)))

(defun orgface--describe-body (body)
  "Describe the template text BODY for JSON encoding."
  (cond
   ((stringp body) (list :body body :body_kind "string"))
   ((and (consp body) (eq (car body) 'file))
    (list :body (format "%s" (cadr body)) :body_kind "file"))
   ((and (consp body) (eq (car body) 'function))
    (list :body (format "%s" (cadr body)) :body_kind "function"))
   ((functionp body) (list :body (format "%s" body) :body_kind "function"))
   (t (list :body :null :body_kind "nil"))))

(defun orgface--describe-template (entry)
  "Describe capture template ENTRY as a plist for JSON encoding."
  (let ((split (orgface--split-template entry)))
    (if (null split)
        ;; A two element entry is a multi-key prefix group, not a template.
        (list :key (format "%s" (or (nth 0 entry) ""))
              :description (format "%s" (or (nth 1 entry) ""))
              :type :null
              :body :null
              :body_kind "nil"
              :group t)
      (let ((head (nth 0 split))
            (body (nth 1 split)))
        (append (list :key (format "%s" (or (nth 0 head) ""))
                      :description (format "%s" (or (nth 1 head) ""))
                      :type (format "%s" (or (nth 2 head) 'entry)))
                (orgface--describe-body body)
                (list :group :false))))))

(defun orgface-info ()
  "Report org-roam locations and dailies capture templates."
  (orgface--require-dailies)
  (orgface--payload
   (list :roam_directory (expand-file-name org-roam-directory)
         :dailies_directory org-roam-dailies-directory
         :dailies_path (expand-file-name org-roam-dailies-directory
                                         org-roam-directory)
         :templates
         (vconcat (mapcar #'orgface--describe-template
                          org-roam-dailies-capture-templates)))))

(defun orgface--with-body (entry body)
  "Copy org-roam capture template ENTRY with its text replaced by BODY.

`:immediate-finish' is appended rather than prepended:
`org-roam-capture--convert-template' walks the property list forwards
building it up with `plist-put', so for duplicated keys the last one wins."
  (let ((split (orgface--split-template entry)))
    (unless split
      (error "Capture template %S has an unsupported shape" (car-safe entry)))
    (append (nth 0 split)
            (list body)
            (nth 2 split)
            (list :immediate-finish t))))

(defun orgface-commit (keys body)
  "Capture BODY into today's daily note using template KEYS.
BODY is a fully expanded capture template string."
  (orgface--require-dailies)
  (let* ((org-roam-dailies-capture-templates
          (mapcar (lambda (entry)
                    (if (equal (car entry) keys)
                        (orgface--with-body entry body)
                      entry))
                  org-roam-dailies-capture-templates))
         (org-capture-last-stored-marker (make-marker)))
    (org-roam-dailies-capture-today nil keys)
    (orgface--payload
     (list :file (or (orgface--stored-file org-capture-last-stored-marker)
                     :null)))))

(defun orgface--set-properties (properties)
  "Set PROPERTIES, alternating names and values, on the entry being captured.

Called in the capture buffer, which is narrowed to what the template
inserted.  A template without a headline has nowhere to put them."
  ;; Point must stay where the template left it: after the drawer if that
  ;; is inserted right there, but not when point is on the headline.
  (let ((here (copy-marker (point) (not (org-at-heading-p)))))
    (goto-char (point-min))
    (if (not (re-search-forward org-outline-regexp-bol nil t))
        (message "No headline to record the user, host and path on")
      (beginning-of-line)
      (while properties
        (org-entry-put (point) (pop properties) (pop properties))))
    (goto-char here)
    (set-marker here nil)))

(defun orgface--capture-with-properties (properties thunk)
  "Call THUNK, which starts a capture, in a frame that goes away after it.
PROPERTIES, alternating names and values, are set on the new entry."
  (orgface--with-capture-frame
   (lambda ()
     (let ((org-capture-mode-hook
            (cons (lambda () (orgface--set-properties properties))
                  org-capture-mode-hook)))
       (funcall thunk)))))

(defun orgface-capture-interactive (keys &rest properties)
  "Run an interactive dailies capture with template KEYS.
PROPERTIES, alternating names and values, are set on the new entry."
  (orgface--require-dailies)
  (orgface--capture-with-properties
   properties
   (lambda ()
     (if (and keys (not (equal keys "")))
         (org-roam-dailies-capture-today nil keys)
       (org-roam-dailies-capture-today))))
  nil)


;;; Captures into a plain file
;;
;; `org todo' takes its text from the same dailies templates as `org commit'
;; but sends it to one ordinary org file.  That is a plain org-capture and
;; not an org-roam one, which would give the file an ID and so turn it into
;; a node.  A plain capture also expands its body once rather than twice,
;; which the CLI allows for when escaping.

(defun orgface--file-template (path keys body immediate)
  "The dailies template KEYS as an `org-capture-templates' entry for PATH.

BODY replaces the template's own text unless it is empty.  With IMMEDIATE
the capture finalises without anyone at a keyboard.  The options that only
org-roam understands, its target among them, are left out."
  (let* ((split (orgface--split-template
                 (or (assoc keys org-roam-dailies-capture-templates)
                     (error "No dailies capture template has key %S" keys))))
         (rest (nth 2 split))
         (options nil))
    (unless split
      (error "Capture template %S has an unsupported shape" keys))
    (while rest
      (let ((option (pop rest))
            (value (pop rest)))
        (unless (memq option org-roam-capture--template-keywords)
          (setq options (plist-put options option value)))))
    (when immediate
      (setq options (plist-put options :immediate-finish t)))
    (append (seq-take (nth 0 split) 3)
            (list (list 'file path)
                  (if (equal body "") (nth 1 split) body))
            options)))

(defun orgface--refresh (path)
  "Bring any buffer visiting PATH up to date with the file.

The daemon keeps the buffer of an earlier capture, and the person edits the
file elsewhere in between.  Capturing into the stale buffer would make Emacs
ask what to do about it, with nobody there to answer."
  (let ((buffer (orgface--visiting path)))
    (when (and buffer (not (verify-visited-file-modtime buffer)))
      (when (buffer-modified-p buffer)
        (error "%s changed on disk and has unsaved changes in the daemon" path))
      (with-current-buffer buffer
        (revert-buffer :ignore-auto :noconfirm :preserve-modes)))))

(defun orgface--capture-file (path keys body immediate)
  "Capture BODY into the org file PATH using dailies template KEYS.
BODY and IMMEDIATE are as `orgface--file-template' takes them."
  (orgface--require-dailies)
  (let ((org-capture-templates
         (list (orgface--file-template path keys body immediate)))
        (org-capture-templates-contexts nil))
    (make-directory (file-name-directory path) t)
    (orgface--refresh path)
    (org-capture nil keys)))

(defun orgface-capture-file (path keys body)
  "Capture BODY into the org file PATH, reporting where it landed.

A file locked by another Emacs, which has unsaved changes to it, is an
error: the usual question about the lock could not be answered."
  (let ((path (expand-file-name path)))
    (cl-letf (((symbol-function 'ask-user-about-lock)
               (lambda (_file opponent)
                 (error "%s has unsaved changes in another Emacs (%s)"
                        path opponent))))
      (orgface--capture-file path keys body t))
    (orgface--payload (list :file path))))

(defun orgface-capture-file-interactive (path keys body &rest properties)
  "Run an interactive capture into the org file PATH with template KEYS.
An empty BODY leaves the template's own text.  PROPERTIES, alternating
names and values, are set on the new entry."
  (orgface--capture-with-properties
   properties
   (lambda ()
     (orgface--capture-file (expand-file-name path) keys body nil)))
  nil)


;;; Topic notes
;;
;; Where `org commit' writes to today's daily note, `org note' writes to a
;; named org-roam topic.  Both are org-roam captures, so a note body is
;; expanded the same number of times as a commit body and needs no separate
;; escaping arithmetic on the CLI side.

(defconst orgface-note-target
  '(file+head "%<%Y%m%d%H%M%S>-${slug}.org" "#+title: ${title}\n")
  "Capture target for the topic notes `orgface-note' writes.

Only reached when the topic does not exist yet: for one that does,
`org-roam-capture--target-truepath' answers with the node's own file and
the head is never inserted.  The shape deliberately matches org-roam's own
default so a topic created here is indistinguishable from one created
interactively.")

(defun orgface--topic-node (topic)
  "An `org-roam-node' titled TOPIC, existing or waiting to be created.

`org-roam-capture-' gives a node with no ID an ID, and its target creates
the file, so a fresh node is all that is needed to make a new topic."
  (or (org-roam-node-from-title-or-alias topic)
      (org-roam-node-create :title topic)))

(defun orgface--note-capture (topic body immediate)
  "Capture BODY as an entry in the org-roam node titled TOPIC.

BODY is a fully expanded capture template string.  With IMMEDIATE the
capture finalises without anyone at a keyboard.  Returns the node captured
into.

The entry lands at the end of the topic's file: the target leaves point at
the start of the file, which is not a heading, and org-capture appends a
top level entry when its target is not an entry."
  (let ((node (orgface--topic-node topic))
        (template (list "n" "context note" 'entry body
                        :target orgface-note-target)))
    (org-roam-capture-
     :node node
     :keys "n"
     :templates (list (if immediate
                          (append template '(:immediate-finish t))
                        template)))
    node))

(defun orgface-note (topic body)
  "Capture BODY into the org-roam topic TOPIC, reporting where it landed."
  (orgface--require-roam)
  (let* ((org-capture-last-stored-marker (make-marker))
         (node (orgface--note-capture topic body t)))
    (orgface--payload
     (list :topic topic
           :id (or (org-roam-node-id node) :null)
           :file (or (orgface--stored-file org-capture-last-stored-marker)
                     (org-roam-node-file node)
                     :null)))))

(defun orgface-note-interactive (topic body)
  "Run an interactive capture of BODY into the org-roam topic TOPIC."
  (orgface--require-roam)
  (orgface--with-capture-frame
   (lambda () (orgface--note-capture topic body nil)))
  nil)

(defun orgface-topic (topic)
  "Report the org-roam node titled TOPIC, with nulls if there is none."
  (orgface--require-roam)
  (let ((node (org-roam-node-from-title-or-alias topic)))
    (orgface--payload
     (list :topic topic
           :id (or (and node (org-roam-node-id node)) :null)
           :file (or (and node (org-roam-node-file node)) :null)))))

;;; The org store
;;
;; Reading org through Emacs rather than through a standalone parser is
;; worth the round trip for one reason: org-element is the definition of
;; what org means, and it is reading the person's own configuration --
;; their link types, their TODO keywords, their in-buffer settings.  No
;; independent parser can promise that.

(defun orgface--raw-payload (json)
  "Encode JSON, already a JSON string, for the CLI to decode.

Distinct from `orgface--payload', which serialises an Elisp
object; passing an exported document through that would encode the JSON
as a JSON string rather than sending it as itself."
  (base64-encode-string (encode-coding-string json 'utf-8) t))

(defun orgface--visiting (path)
  "The live buffer visiting PATH, or nil."
  (find-buffer-visiting (expand-file-name path)))

(defun orgface-export (path backend)
  "Export the org file at PATH with the org-export BACKEND, as text.

BACKEND is named as org names it -- \"html\", \"latex\", \"ascii\" -- and
the matching `ox-BACKEND' library is loaded if it is not already, so this
works for any exporter the person has installed rather than a list fixed
here.

The text comes back rather than being written: where a rendering belongs
is the CLI's question, and answering it here would need this function to
know about output directories it has no business knowing about.

A buffer already visiting PATH is used in preference to re-reading the
file, and one opened here is killed again, exactly as
`orgface-export-json' does."
  (orgface--require (intern (concat "ox-" backend)))
  (let* ((file (expand-file-name path))
         (existing (orgface--visiting file))
         (buffer (or existing (find-file-noselect file t))))
    (unwind-protect
        (with-current-buffer buffer
          (let ((org-export-with-broken-links t))
            (orgface--payload
             (org-export-as (intern backend)))))
      (unless existing (kill-buffer buffer)))))

(defun orgface-export-json (path)
  "Export the org file at PATH as ox-json JSON.

A buffer already visiting PATH is used in preference to re-reading the
file, so what comes back is what Emacs currently has -- including edits
not yet saved.  That is the point of asking Emacs at all; a caller
wanting the file as stored should read the file.

A buffer opened here is killed again, so that repeated exports do not
accumulate buffers in a long-lived daemon."
  (orgface--require 'ox-json)
  (let* ((file (expand-file-name path))
         (existing (orgface--visiting file))
         (buffer (or existing (find-file-noselect file t))))
    (unwind-protect
        (with-current-buffer buffer
          (let ((org-export-with-broken-links t))
            (orgface--raw-payload
             ;; Deterministic refs, so that exporting the same document
             ;; twice compares equal.  The CLI recomputes its own refs
             ;; regardless, but a payload that changed every call would
             ;; defeat any caching or diffing on the way.
             (org-export-as 'json nil nil nil
                            (list :json-deterministic-refs t)))))
      (unless existing (kill-buffer buffer)))))

(defun orgface-buffer-state (path)
  "Report whether Emacs holds PATH, and whether it has unsaved changes.

Asked before writing a file, so that unsaved work is never silently
overwritten by a store that is only one of several writers."
  (let* ((file (expand-file-name path))
         (buffer (orgface--visiting file)))
    (orgface--payload
     (list :path file
           :visiting (if buffer t :false)
           :modified (if (and buffer (buffer-modified-p buffer)) t :false)))))

(defun orgface-revert (path)
  "Reload PATH into its buffer, if Emacs has one.

Called after writing the file from outside, so Emacs is not left showing
content that is no longer what is on disk."
  (let* ((file (expand-file-name path))
         (buffer (orgface--visiting file)))
    (when buffer
      (with-current-buffer buffer
        (revert-buffer :ignore-auto :noconfirm :preserve-modes)))
    (orgface--payload
     (list :path file :reverted (if buffer t :false)))))

(provide 'orgface-bootstrap)
;;; bootstrap.el ends here
